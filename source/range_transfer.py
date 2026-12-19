"""Bounded HTTP range downloads with persistent per-range checkpoints."""

from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass
import hashlib
from http.client import IncompleteRead
import json
import os
from pathlib import Path
import re
import shutil
import stat
from threading import Event, Lock
import time
from urllib.error import HTTPError, URLError
from urllib.request import Request


MAX_WORKERS = 4
MAX_PARTS = 256
MIN_PART_SIZE = 512 * 1024
TARGET_PART_SIZE = 8 * 1024 * 1024
READ_SIZE = 128 * 1024
SOCKET_TIMEOUT = 15
ATTEMPTS = 3
FREE_SPACE_MARGIN = 32 * 1024 * 1024
RANGE_HEADER = re.compile(r"bytes ([0-9]{1,18})-([0-9]{1,18})/([0-9]{1,18})", re.IGNORECASE)
STRONG_TAG = re.compile(r'"[\x21\x23-\x7e\x80-\xff]*"')
UNSUPPORTED = {400, 405, 416, 501}
RETRYABLE_HTTP = {408, 429, 500, 502, 503, 504}
CHECKPOINT_DIR = re.compile(r"range-v1-[a-f0-9]{64}")
CHECKPOINT_PART = re.compile(r"[0-9]{3}\.part")


class RangeTransferError(Exception):
    """A segmented transfer failed; compatible checkpoints are still available."""


class RangeDiskSpaceError(RangeTransferError):
    pass


class _RangeUnavailable(Exception):
    """The server cannot provide a safe partial response for this resource."""


class _Stopped(Exception):
    """Another range has already stopped this attempt."""


class _ShortRead(Exception):
    pass


@dataclass(frozen=True)
class _Representation:
    url: str
    total: int
    tag: str


@dataclass(frozen=True)
class _Part:
    start: int
    end: int
    path: Path

    @property
    def size(self):
        return self.end - self.start + 1


def _send(opener, url, agent, start, end, tag=""):
    headers = {
        "User-Agent": agent,
        "Accept-Encoding": "identity",
        "Range": f"bytes={start}-{end}",
    }
    if tag:
        headers["If-Range"] = tag
    try:
        return opener.open(Request(url, headers=headers), timeout=SOCKET_TIMEOUT)
    except HTTPError as exc:
        exc.close()
        if exc.code in UNSUPPORTED:
            raise _RangeUnavailable from exc
        raise


def _describe(response, start, end, validate_url):
    url = validate_url(response.geturl())
    if response.getcode() != 206:
        raise _RangeUnavailable
    encoding = response.headers.get("Content-Encoding", "identity").strip().lower()
    content_type = response.headers.get("Content-Type", "").lower()
    if encoding != "identity" or content_type.startswith(("text/html", "multipart/")):
        raise _RangeUnavailable
    value = response.headers.get("Content-Range", "").strip()
    match = RANGE_HEADER.fullmatch(value)
    if not match:
        raise _RangeUnavailable
    first, last, total = map(int, match.groups())
    if first != start or last != end or last >= total:
        raise _RangeUnavailable
    length = response.headers.get("Content-Length")
    if length is not None and length.strip() != str(end - start + 1):
        raise _RangeUnavailable
    tag = response.headers.get("ETag", "").strip()
    return _Representation(url, total, tag if STRONG_TAG.fullmatch(tag) else "")


def _part_size(total):
    by_workers = (total + MAX_WORKERS - 1) // MAX_WORKERS
    by_part_limit = (total + MAX_PARTS - 1) // MAX_PARTS
    return max(MIN_PART_SIZE, min(TARGET_PART_SIZE, by_workers), by_part_limit)


def _is_reparse(info):
    return bool(getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT)


def _safe_directory(path):
    info = path.lstat()
    return stat.S_ISDIR(info.st_mode) and not _is_reparse(info)


def _checkpoint_path(cache, remote, sha1, part_size):
    if sha1:
        identity = [sha1.lower()]
    else:
        # An ETag only validates this exact resource, not another CDN URL.
        identity = [remote.url, remote.tag]
    key = json.dumps([remote.total, part_size, identity], ensure_ascii=True)
    digest = hashlib.sha256(key.encode("ascii")).hexdigest()
    return cache / ("range-v1-" + digest)


def _saved_bytes(part):
    try:
        info = part.path.lstat()
    except FileNotFoundError:
        return 0
    if not stat.S_ISREG(info.st_mode) or _is_reparse(info) or info.st_nlink != 1:
        raise RangeTransferError("Invalid checkpoint file")
    if info.st_size > part.size:
        part.path.unlink()
        return 0
    return info.st_size


def _check_space(parts_dir, target_dir, needed, total):
    if parts_dir.stat().st_dev == target_dir.stat().st_dev:
        if shutil.disk_usage(target_dir).free < needed + total + FREE_SPACE_MARGIN:
            raise RangeDiskSpaceError
    elif (shutil.disk_usage(parts_dir).free < needed + FREE_SPACE_MARGIN or
          shutil.disk_usage(target_dir).free < total + FREE_SPACE_MARGIN):
        raise RangeDiskSpaceError


def _transfer_part(part, remote, url, sha1, opener, validate_url, agent, cancel, check, advance):
    for attempt in range(ATTEMPTS):
        check()
        start = part.start + _saved_bytes(part)
        if start > part.end:
            return
        try:
            with _send(opener, url, agent, start, part.end, remote.tag) as response:
                current = _describe(response, start, part.end, validate_url)
                if (current.total != remote.total or
                    (remote.tag and current.tag != remote.tag) or
                    (not sha1 and current.url != remote.url)):
                    raise _RangeUnavailable
                with part.path.open("ab") as checkpoint:
                    remaining = part.end - start + 1
                    read = getattr(response, "read1", response.read)
                    while remaining:
                        check()
                        interrupted = False
                        try:
                            chunk = read(min(READ_SIZE, remaining))
                        except IncompleteRead as exc:
                            chunk, interrupted = exc.partial, True
                        if not chunk:
                            raise _ShortRead
                        if len(chunk) > remaining:
                            raise _RangeUnavailable
                        checkpoint.write(chunk)
                        remaining -= len(chunk)
                        advance(len(chunk))
                        if interrupted and remaining:
                            raise _ShortRead
                return
        except HTTPError as exc:
            if exc.code not in RETRYABLE_HTTP or attempt == ATTEMPTS - 1:
                raise
        except (_ShortRead, URLError, TimeoutError, ConnectionError) as exc:
            if attempt == ATTEMPTS - 1:
                raise RangeTransferError("Incomplete range transfer") from exc
        cancel.wait(attempt + 1)


def _assemble(parts, dest, check_cancel):
    out = dest.open("xb")
    try:
        with out:
            for part in parts:
                if _saved_bytes(part) != part.size:
                    raise RangeTransferError("Incomplete checkpoint for assembly")
                with part.path.open("rb") as checkpoint:
                    while chunk := checkpoint.read(READ_SIZE):
                        check_cancel()
                        out.write(chunk)
            check_cancel()
    except BaseException:
        dest.unlink(missing_ok=True)
        raise


def download(url, dest, *, sha1, cache_dir, cancel, opener, validate_url, user_agent, progress,
             started, check_cancel, assembling=lambda: None):
    """Stage a complete download at dest, or return False to request a full GET.

    The caller owns the cache lock and validates bytes before publishing dest.
    Checkpoints survive failure, cancellation and a fallback to a full GET.
    """
    check_cancel()
    try:
        with _send(opener, url, user_agent, 0, 0) as response:
            remote = _describe(response, 0, 0, validate_url)
        if not sha1 and not remote.tag:
            return False
        size = _part_size(remote.total)
        cache_dir.mkdir(parents=True, exist_ok=True)
        if not _safe_directory(cache_dir):
            raise RangeTransferError("Invalid cache directory")
        parts_dir = _checkpoint_path(cache_dir, remote, sha1, size)
        parts_dir.mkdir(exist_ok=True)
        if not _safe_directory(parts_dir):
            raise RangeTransferError("Invalid checkpoint directory")
        parts = [
            _Part(start, min(remote.total, start + size) - 1, parts_dir / f"{index:03}.part")
            for index, start in enumerate(range(0, remote.total, size))
        ]
        sizes = [_saved_bytes(part) for part in parts]
        done = sum(sizes)
        _check_space(parts_dir, dest.parent, remote.total - done, remote.total)
        pending = [part for part, cached in zip(parts, sizes) if cached < part.size]
        workers = min(MAX_WORKERS, len(pending))
        started(workers, done, remote.total)
        progress(done, remote.total)
        if pending:
            stop, lock = Event(), Lock()
            last_update = time.monotonic()

            def check():
                check_cancel()
                if stop.is_set():
                    raise _Stopped

            def advance(count):
                nonlocal done, last_update
                with lock:
                    done += count
                    now = time.monotonic()
                    if now - last_update >= .15:
                        progress(done, remote.total)
                        last_update = now

            with ThreadPoolExecutor(max_workers=workers) as pool:
                futures = [
                    pool.submit(_transfer_part, part, remote, url, sha1, opener, validate_url,
                                user_agent, cancel, check, advance)
                    for part in pending
                ]
                try:
                    for future in as_completed(futures):
                        future.result()
                except BaseException:
                    stop.set()
                    for future in futures:
                        future.cancel()
                    raise
        progress(remote.total, remote.total)
        assembling()
        _assemble(parts, dest, check_cancel)
        return True
    except _RangeUnavailable:
        return False


def discard(cache_dir):
    """Remove this module's checkpoints only; leave the caller's lock and files."""
    try:
        if not _safe_directory(cache_dir):
            return
        for folder in cache_dir.iterdir():
            if not CHECKPOINT_DIR.fullmatch(folder.name) or not _safe_directory(folder):
                continue
            for piece in folder.iterdir():
                if CHECKPOINT_PART.fullmatch(piece.name):
                    try:
                        piece.unlink()
                    except OSError:
                        pass
            try:
                folder.rmdir()
            except OSError:
                pass
    except OSError:
        pass
