import subprocess
import sys

child = r'''
import errno
import os
import sys

fd = os.open(os.devnull, os.O_RDONLY)
if sys.argv[1] == "empty":
    os.closerange(0, 0)
try:
    os.fstat(fd)
except OSError as exc:
    os._exit(42 if exc.errno == errno.EBADF else 43)
os._exit(0)
'''

for case in ("control", "empty"):
    result = subprocess.run(
        [sys.executable, "-I", "-c", child, case],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        close_fds=True,
        timeout=5,
    )
    print(f"{case}: {result.returncode}")
