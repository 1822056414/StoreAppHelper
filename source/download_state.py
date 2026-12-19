"""Persist in-progress jobs and lock their download state across windows."""
from contextlib import contextmanager
import hashlib
import os
from pathlib import Path
import re
import time
import uuid


CACHE_NAME = ".storeapphelper-resume"
JOB_NAME = re.compile(r"[0-9]{8}-[0-9]{6}-[a-f0-9]{6}\Z")


class DownloadBusy(Exception):
    pass


def key_for(*parts):
    return hashlib.sha256("\0".join(parts).encode("utf-8")).hexdigest()


@contextmanager
def locked(path):
    path.parent.mkdir(parents=True, exist_ok=True)
    # Never unlink a lock file while another process may hold an open handle to it.
    with path.open("a+b") as stream:
        stream.seek(0)
        if os.name == "nt":
            import msvcrt
            try:
                msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 1)
            except OSError as exc:
                raise DownloadBusy from exc
        else:
            import fcntl
            try:
                fcntl.flock(stream.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError as exc:
                raise DownloadBusy from exc
        yield


@contextmanager
def job_folder(target, key):
    target = Path(target)
    job = target / CACHE_NAME / "jobs" / key
    marker = job / "folder.txt"
    with locked(job / "job.lock"):
        try:
            previous = marker.read_text(encoding="ascii")
        except (FileNotFoundError, UnicodeError):
            previous = ""
        if JOB_NAME.fullmatch(previous) and (target / previous).is_dir() and not (target / previous).is_symlink():
            folder = target / previous
        else:
            name = time.strftime("%Y%m%d-%H%M%S") + "-" + uuid.uuid4().hex[:6]
            folder = target / name
            folder.mkdir()
            temp = job / "folder.tmp"
            temp.write_text(name, encoding="ascii")
            temp.replace(marker)
        yield folder
        marker.unlink(missing_ok=True)
