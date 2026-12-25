"""A temporary folder with a short path, because the address of a socket has room for about 100 characters."""
import os
import tempfile


def make(prefix: str = "tmp") -> str:
    try:
        return tempfile.mkdtemp(dir="/var/tmp", prefix=prefix)
    except OSError:
        # A thread may not write there. conftest.py puts a folder in between, so take the one around that.
        return tempfile.mkdtemp(dir=os.path.dirname(tempfile.gettempdir()), prefix=prefix)
