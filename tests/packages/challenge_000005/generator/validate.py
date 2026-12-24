import ast
import os
from pathlib import Path

assert not Path("vaultd.py.in").exists()
path = Path("vaultd")
source = path.read_text()
ast.parse(source)
assert source.startswith("#!/usr/bin/python3\n")
assert os.access(path, os.X_OK)
for needle in ('ADMIN_USER = "admin"', 'ADMIN_PATH = "vault"', 'LOGIN_PATH = "login"',
               'COOKIE_NAME = "sid"', 'TOKEN_PATH = "/flag"'):
    assert needle in source
for marker in ("__ADMIN_USER__", "__ADMIN_PATH__", "__LOGIN_PATH__", "__COOKIE_NAME__"):
    assert marker not in source
