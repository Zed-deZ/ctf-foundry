"""Compile a default-deny Linux syscall policy through libseccomp."""
import ctypes as c
import errno
import os
from contextlib import contextmanager

from .contracts import require

ALLOWED = """
read write open close stat fstat lstat poll lseek mmap mprotect munmap brk
rt_sigaction rt_sigprocmask rt_sigreturn ioctl pread64 pwrite64 readv writev
access pipe select sched_yield mremap msync mincore madvise dup dup2 pause nanosleep
getitimer alarm setitimer getpid sendfile connect accept sendto recvfrom sendmsg recvmsg
shutdown bind listen getsockname getpeername socketpair setsockopt getsockopt
fork vfork execve exit wait4 kill uname fcntl flock fsync fdatasync truncate ftruncate
getdents getcwd chdir fchdir rename mkdir rmdir creat link unlink symlink readlink
chmod fchmod umask gettimeofday getrlimit getrusage sysinfo times getuid getgid geteuid
getegid getppid getpgrp setsid getgroups getresuid getresgid getpgid getsid
setpgid sigaltstack utime statfs fstatfs arch_prctl gettid futex sched_getaffinity
getdents64 set_tid_address restart_syscall clock_gettime clock_getres clock_nanosleep
exit_group epoll_wait epoll_ctl tgkill utimes waitid openat mkdirat newfstatat
unlinkat renameat linkat symlinkat readlinkat fchmodat faccessat pselect6 ppoll
set_robust_list splice tee sync_file_range utimensat epoll_pwait signalfd
timerfd_create eventfd fallocate timerfd_settime timerfd_gettime accept4 signalfd4
eventfd2 epoll_create1 dup3 pipe2 preadv pwritev recvmmsg sendmmsg prlimit64
getrandom memfd_create getcpu renameat2 copy_file_range preadv2 pwritev2
statx rseq close_range faccessat2 fchmodat2 time getxattr lgetxattr fgetxattr
listxattr llistxattr flistxattr
""".split()


class Arg(c.Structure):
    _fields_ = [("index", c.c_uint), ("op", c.c_int),
                ("a", c.c_uint64), ("b", c.c_uint64)]


@contextmanager
def policy_fd(*, debug=False):
    lib = c.CDLL("libseccomp.so.2")
    lib.seccomp_init.restype = c.c_void_p
    lib.seccomp_rule_add_array.argtypes = [c.c_void_p, c.c_uint32, c.c_int, c.c_uint, c.POINTER(Arg)]
    lib.seccomp_export_bpf.argtypes = [c.c_void_p, c.c_int]
    lib.seccomp_release.argtypes = [c.c_void_p]
    lib.seccomp_syscall_resolve_name.argtypes = [c.c_char_p]
    error = 0x00050000
    allow = 0x7fff0000
    ctx = lib.seccomp_init(error | errno.EPERM)
    require(ctx, "seccomp unavailable")

    def rule(name, action=allow, arg=None):
        num = lib.seccomp_syscall_resolve_name(name.encode())
        if num == -1:
            return  # Unknown syscalls stay denied.
        result = lib.seccomp_rule_add_array(ctx, action, num, int(arg is not None),
                                            c.byref(arg) if arg is not None else None)
        require(result == 0, f"seccomp rule failed for {name}")

    fd = os.memfd_create("policy", os.MFD_CLOEXEC)
    try:
        for name in ALLOWED:
            rule(name)
        # SCMP_CMP_MASKED_EQ, no new namespaces, including CLONE_NEWTIME.
        rule("clone", arg=Arg(0, 7, 0x7e020080, 0))
        rule("clone3", error | errno.ENOSYS)
        if debug:
            # strace normalizes its own real/effective IDs before exec.
            same_ids = (Arg * 2)(Arg(0, 4, 1000, 0), Arg(1, 4, 1000, 0))
            for name in ("setreuid", "setregid"):
                num = lib.seccomp_syscall_resolve_name(name.encode())
                require(lib.seccomp_rule_add_array(ctx, allow, num, 2, same_ids) == 0,
                        "seccomp ID guard unavailable")
            # x86-64. Trace only newly launched, consenting children (TRACEME).
            # No ATTACH, SEIZE, process_vm_* or capability grant.
            for request in (
                0, 1, 2, 3, 4, 5, 6, 7, 8, 9,  # TRACEME, peek/poke, run control
                12, 13, 14, 15, 17, 18, 19, 24,  # registers, detach, syscall
                0x4200, 0x4201, 0x4202, 0x4203, 0x4204, 0x4205,  # options, signals, regsets
                0x420a, 0x420b, 0x420e,  # signal masks and syscall info
            ):
                rule("ptrace", arg=Arg(0, 4, request, 0))
        for family in (1, 2, 10):  # Unix and IP within an isolated network namespace
            rule("socket", arg=Arg(0, 4, family, 0))
        require(lib.seccomp_export_bpf(ctx, fd) == 0, "seccomp compile failed")
        os.lseek(fd, 0, 0)
        yield fd
    finally:
        os.close(fd)
        lib.seccomp_release(ctx)
