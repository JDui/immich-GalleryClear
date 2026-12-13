"""Assemble a small, relocatable Python runtime from the Debian build stage."""
import os
import re
import shutil
import subprocess
import sysconfig
from pathlib import Path

root = Path("/runtime")
stdlib = Path(sysconfig.get_path("stdlib"))


def copy(path):
    source = Path(os.path.normpath(path))
    target = root / source.relative_to("/")
    target.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(source, target)


# Keep the standard library, runtime packages, metadata and licenses. No build tools.
shutil.copytree(
    stdlib, root / stdlib.relative_to("/"),
    ignore=shutil.ignore_patterns(
        "__pycache__", "*.pyc", "ensurepip", "idlelib", "tkinter", "_tkinter.*", "turtledemo",
        "pip", "pip-*.dist-info", "wheel", "wheel-*.dist-info", "pkg_resources",
        "setuptools", "setuptools-*.dist-info", "_distutils_hack", "distutils-precedence.pth",
    ),
)
python = Path("/usr/local/bin/python3.11")
copy(python)
copy("/usr/local/bin/uvicorn")
for name in ("python", "python3"):
    (root / "usr/local/bin" / name).symlink_to(python.name)

# Resolve the loader and transitive dependencies for this architecture, including
# SQLite, OpenSSL and extension modules loaded after interpreter startup.
binaries = [python, *root.rglob("*.so")]
linked = subprocess.check_output(["ldd", *binaries], text=True)
if "not found" in linked:
    raise RuntimeError(linked)
for library in set(re.findall(r"\s(/\S+) \(0x", linked)):
    copy(library)
for library in Path("/usr/lib").glob("*-linux-*/libgcc_s.so.1"):
    copy(library)

for path in ("/etc/nsswitch.conf", "/etc/ssl/certs/ca-certificates.crt",
             "/usr/lib/ssl/cert.pem", "/usr/lib/ssl/openssl.cnf", "/etc/localtime"):
    copy(path)
shutil.copytree("/usr/share/zoneinfo", root / "usr/share/zoneinfo", symlinks=True)
for notice in Path("/usr/share/doc").glob("*/copyright"):
    copy(notice)

(root / "etc/passwd").write_text("root:x:0:0::/root:/bin/false\nappuser:x:1000:1000::/app:/bin/false\n")
(root / "etc/group").write_text("root:x:0:\nappuser:x:1000:\n")
(root / "tmp").mkdir()
(root / "tmp").chmod(0o1777)
(root / "app/data").mkdir(parents=True)
for path in (root / "app", root / "app/data"):
    os.chown(path, 1000, 1000)
