import json
import os
import re
from pathlib import Path


def fail(message):
    raise SystemExit(message)


parameters = json.loads(Path("/payload/parameters.json").read_text())
if not isinstance(parameters, dict) or set(parameters) != {
        "admin_user", "admin_path", "login_path", "cookie_name"}:
    fail("bad parameters")
admin_user = parameters["admin_user"]
admin_path = parameters["admin_path"]
login_path = parameters["login_path"]
cookie_name = parameters["cookie_name"]
if not isinstance(admin_user, str) or not re.fullmatch(r"[a-z0-9_]{1,16}", admin_user):
    fail("bad admin_user")
for value in (admin_path, login_path):
    if not isinstance(value, str) or not re.fullmatch(r"[a-z0-9_-]{1,24}", value):
        fail("bad path")
if admin_path == login_path or admin_path in ("robots.txt", "internal") or login_path.split("/")[0] == "internal":
    fail("conflicting paths")
if not isinstance(cookie_name, str) or not re.fullmatch(r"[a-z0-9_]{1,16}", cookie_name):
    fail("bad cookie_name")

template = Path("vaultd.py.in").read_text()
source = (template.replace("__ADMIN_USER__", admin_user)
          .replace("__ADMIN_PATH__", admin_path)
          .replace("__LOGIN_PATH__", login_path)
          .replace("__COOKIE_NAME__", cookie_name))
for placeholder in ("__ADMIN_USER__", "__ADMIN_PATH__", "__LOGIN_PATH__", "__COOKIE_NAME__"):
    if placeholder in source:
        fail("unresolved template placeholder")
out = Path("vaultd")
out.write_text(source)
os.chmod(out, 0o755)
