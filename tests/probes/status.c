/* Negative permission checks on the test process and its own namespace. */
#define _GNU_SOURCE
#include <errno.h>
#include <fcntl.h>
#include <limits.h>
#include <sched.h>
#include <stdio.h>
#include <sys/ptrace.h>
#include <unistd.h>

static int missing(const char *path) {
    return access(path, F_OK) == -1 && errno == ENOENT;
}

static int readonly(const char *path) {
    if (access(path, R_OK) != 0) return 0;
    int fd = open(path, O_WRONLY);
    if (fd < 0) return errno == EROFS;
    close(fd);
    return 0;
}

static int blocked(enum __ptrace_request request) {
    /* No process can have this PID. EPERM must come before any target lookup. */
    return ptrace(request, INT_MAX, 0, 0) == -1 && errno == EPERM;
}

int main(int argc, char **argv) {
    if (argc != 2) return 2;
    printf("{\"uid\":%u,\"no_host_file\":%d,\"no_proc\":%d,\"no_flag\":%d,"
           "\"no_verifier\":%d,\"gcc_read_only\":%d,\"headers_read_only\":%d,"
           "\"unshare_denied\":%d,\"attach_denied\":%d,\"seize_denied\":%d}\n",
           getuid(), missing(argv[1]), missing("/proc"), missing("/flag"),
           missing("/payload/verify.py"), readonly("/usr/bin/gcc"), readonly("/usr/include/stdio.h"),
           unshare(0) == -1 && errno == EPERM, blocked(PTRACE_ATTACH), blocked(PTRACE_SEIZE));
    return 0;
}
