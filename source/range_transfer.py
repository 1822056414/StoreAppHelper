"""Bounded HTTP range downloads with persistent per-range checkpoints."""

from collections import deque
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass
import hashlib
from http.client import HTTPException, IncompleteRead
import json
import os
from pathlib import Path
import re
import shutil
import stat
from threading import Condition, Event
import time
from urllib.error import HTTPError, URLError
from urllib.request import Request


MAX_WORKERS = 4
MAX_CONNECTIONS = 16
MAX_SOURCES = 3
MAX_PARTS = 256
MAX_SPLITS = 256
MIN_PART_SIZE = 512 * 1024
MIN_SPLIT_SIZE = 512 * 1024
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
CHECKPOINT_PART = re.compile(r"[0-9]{3}(?:-[0-9]{18})?\.part")
SPLIT_PART = re.compile(r"([0-9]{3})-([0-9]{18})\.part")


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


@dataclass
class _Source:
    url: str
    opener: object
    remote: _Representation
    paused_until: float = 0.0


@dataclass(eq=False)
class _Part:
    start: int
    end: int
    path: Path
    index: int = 0
    saved: int = 0

    @property
    def size(self):
        return self.end - self.start + 1

    @property
    def remaining(self):
        return self.size - self.saved


def _send(opener, url, agent, start, end, tag="", timeout=SOCKET_TIMEOUT):
    headers = {
        "User-Agent": agent,
        "Accept-Encoding": "identity",
        "Range": f"bytes={start}-{end}",
    }
    if tag:
        headers["If-Range"] = tag
    try:
        return opener.open(Request(url, headers=headers), timeout=timeout)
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


def _load_parts(parts_dir, part_size, total):
    parts = []
    offsets = [[] for _ in range(0, total, part_size)]
    splits = 0
    for path in parts_dir.iterdir():
        match = SPLIT_PART.fullmatch(path.name)
        if match is None:
            continue
        index, offset = map(int, match.groups())
        if index >= len(offsets) or not 0 < offset < min(part_size, total - index * part_size):
            raise RangeTransferError("Invalid checkpoint split")
        offsets[index].append((offset, path))
        splits += 1
        if splits > MAX_SPLITS:
            raise RangeTransferError("Too many checkpoint splits")
    for index, cuts in enumerate(offsets):
        first = index * part_size
        end = min(total, first + part_size)
        start, path = first, parts_dir / f"{index:03}.part"
        for offset, new_path in sorted(cuts):
            parts.append(_Part(start, first + offset - 1, path, index))
            start, path = first + offset, new_path
        parts.append(_Part(start, end - 1, path, index))
    for part in parts:
        part.saved = _saved_bytes(part)
    return parts, splits


def _check_space(parts_dir, target_dir, needed, total):
    if parts_dir.stat().st_dev == target_dir.stat().st_dev:
        if shutil.disk_usage(target_dir).free < needed + total + FREE_SPACE_MARGIN:
            raise RangeDiskSpaceError
    elif (shutil.disk_usage(parts_dir).free < needed + FREE_SPACE_MARGIN or
          shutil.disk_usage(target_dir).free < total + FREE_SPACE_MARGIN):
        raise RangeDiskSpaceError


def _probe(url, opener, agent, validate_url, timeout=SOCKET_TIMEOUT):
    with _send(opener, url, agent, 0, 0, timeout=timeout) as response:
        return _Source(url, opener, _describe(response, 0, 0, validate_url))


def _download_sources(primary, alternates, sha1, agent, validate_url, check_cancel):
    if not sha1 or not alternates:
        return [primary]
    identities = {(primary.url, id(primary.opener))}
    candidates = []
    for url, opener in alternates:
        identity = (url, id(opener))
        if identity in identities:
            continue
        identities.add(identity)
        candidates.append((url, opener))
        if len(candidates) == MAX_SOURCES - 1:
            break
    if not candidates:
        return [primary]

    def compatible(candidate):
        url, opener = candidate
        try:
            source = _probe(url, opener, agent, validate_url, timeout=4)
        except (_RangeUnavailable, URLError, TimeoutError, ConnectionError, HTTPException):
            return None
        return source if source.remote.total == primary.remote.total else None

    with ThreadPoolExecutor(max_workers=len(candidates)) as pool:
        results = list(pool.map(compatible, candidates))
    check_cancel()
    return [primary, *(source for source in results if source is not None)]


def _read_range(part, source, sha1, validate_url, agent, check, gate, advance):
    with gate:
        start, end = part.start + part.saved, part.end
    if start > end:
        return
    remote = source.remote
    with _send(source.opener, source.url, agent, start, end, remote.tag) as response:
        current = _describe(response, start, end, validate_url)
        if (current.total != remote.total or (remote.tag and current.tag != remote.tag) or
            (not sha1 and current.url != remote.url)):
            raise _RangeUnavailable
        with part.path.open("ab") as checkpoint:
            read = getattr(response, "read1", response.read)
            while True:
                check()
                with gate:
                    length = min(READ_SIZE, part.remaining)
                if not length:
                    return
                interrupted = False
                try:
                    chunk = read(length)
                except IncompleteRead as exc:
                    chunk, interrupted = exc.partial, True
                if not chunk:
                    raise _ShortRead
                if len(chunk) > length:
                    raise _RangeUnavailable
                with gate:
                    # An idle worker may have taken the tail while this read was
                    # waiting on the socket. Never write bytes into its interval.
                    chunk = chunk[:part.remaining]
                    checkpoint.write(chunk)
                    part.saved += len(chunk)
                    advance(len(chunk))
                    if interrupted and part.remaining:
                        raise _ShortRead


def _ready_source(available, cancel, check, gate):
    while True:
        check()
        with gate:
            now = time.monotonic()
            for _ in range(len(available)):
                candidate = available.popleft()
                if candidate.paused_until <= now:
                    return candidate
                available.append(candidate)
            until = min(candidate.paused_until for candidate in available)
        if until == float("inf"):
            return None
        cancel.wait(max(0, min(until - now, .1)))


def _transfer_part(part, sources, worker, sha1, validate_url, agent, cancel, check, gate, advance):
    start = worker % len(sources)
    available = deque(sources[start:] + sources[:start])
    failure = None
    expired = None
    for attempt in range(ATTEMPTS):
        source = _ready_source(available, cancel, check, gate)
        if source is None:
            break
        try:
            _read_range(part, source, sha1, validate_url, agent, check, gate, advance)
            return
        except _RangeUnavailable as exc:
            failure = failure or exc
        except HTTPError as exc:
            failure = exc
            if exc.code in (401, 403, 404, 410):
                expired = exc
            if exc.code in (429, 503):
                # Share the server's cooldown with other workers using this
                # endpoint. Avoid any more requests this run for a long wait.
                raw = exc.headers.get("Retry-After", "").strip() if exc.headers else ""
                delay = max(attempt + 2, int(raw)) if re.fullmatch(r"[0-9]{1,8}", raw) else attempt + 2
                until = time.monotonic() + delay if delay <= SOCKET_TIMEOUT else float("inf")
                with gate:
                    source.paused_until = max(source.paused_until, until)
            if exc.code in RETRYABLE_HTTP:
                available.append(source)
        except (_ShortRead, URLError, TimeoutError, ConnectionError, HTTPException) as exc:
            failure = RangeTransferError("Incomplete range transfer")
            failure.__cause__ = exc
            available.append(source)
        if not available:
            break
        if len(sources) == 1 and attempt + 1 < ATTEMPTS:
            cancel.wait(attempt + 1)
    raise expired or failure or RangeTransferError("All download sources are throttled")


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


def _fetch_pending(parts, splits, workers, part_size, sources, sha1, cancel, validate_url, user_agent,
                   progress, check_cancel):
    pending = deque(part for part in parts if part.remaining)
    gate, stop = Condition(), Event()
    active = set()
    total = sources[0].remote.total
    done = sum(part.saved for part in parts)
    last_update = time.monotonic()

    def check():
        check_cancel()
        if stop.is_set():
            raise _Stopped

    def advance(count):
        nonlocal done, last_update
        done += count
        now = time.monotonic()
        if now - last_update >= .15:
            progress(done, total)
            last_update = now

    def claim():
        nonlocal splits
        with gate:
            while True:
                check()
                if pending:
                    part = pending.popleft()
                    active.add(part)
                    return part
                if not active:
                    return None
                slow = max(active, key=lambda part: (part.remaining, -part.start))
                if splits < MAX_SPLITS and slow.remaining >= 2 * MIN_SPLIT_SIZE:
                    start = slow.end + 1 - slow.remaining // 2
                    offset = start - slow.index * part_size
                    path = slow.path.with_name(f"{slow.index:03}-{offset:018}.part")
                    # Persist the boundary before either worker starts writing
                    # to the new interval. An empty file is a valid checkpoint.
                    path.touch(exist_ok=False)
                    tail = _Part(start, slow.end, path, slow.index)
                    slow.end = start - 1
                    parts.append(tail)
                    active.add(tail)
                    splits += 1
                    return tail
                gate.wait(.10)

    def worker(index):
        while (part := claim()) is not None:
            try:
                _transfer_part(part, sources, index, sha1, validate_url, user_agent, cancel, check, gate, advance)
            finally:
                with gate:
                    active.remove(part)
                    gate.notify_all()

    with ThreadPoolExecutor(max_workers=workers) as pool:
        futures = [pool.submit(worker, index) for index in range(workers)]
        try:
            for future in as_completed(futures):
                future.result()
        except BaseException:
            with gate:
                stop.set()
                gate.notify_all()
            raise


def download(url, dest, *, sha1, cache_dir, cancel, opener, validate_url, user_agent, progress,
             started, check_cancel, assembling=lambda: None, max_connections=MAX_WORKERS,
             alternates=(), sources_started=lambda _: None):
    """Stage a complete download at dest, or return False to request a full GET.

    The caller owns the cache lock and validates bytes before publishing dest.
    Checkpoints survive failure, cancellation and a fallback to a full GET.
    Alternate URLs must already be validated and verified to serve this package.
    """
    check_cancel()
    max_connections = max(1, min(MAX_CONNECTIONS, int(max_connections)))
    try:
        primary = _probe(url, opener, user_agent, validate_url)
        remote = primary.remote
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
        parts, splits = _load_parts(parts_dir, size, remote.total)
        done = sum(part.saved for part in parts)
        _check_space(parts_dir, dest.parent, remote.total - done, remote.total)
        slots = sum(max(1, part.remaining // MIN_SPLIT_SIZE) for part in parts if part.remaining)
        workers = min(max_connections, slots)
        started(workers, done, remote.total)
        progress(done, remote.total)
        if workers:
            sources = _download_sources(primary, alternates, sha1, user_agent, validate_url, check_cancel) if workers > 1 else [primary]
            sources = sources[:workers]
            sources_started(len(sources))
            _fetch_pending(parts, splits, workers, size, sources, sha1, cancel, validate_url, user_agent, progress,
                           check_cancel)
        progress(remote.total, remote.total)
        assembling()
        _assemble(sorted(parts, key=lambda part: part.start), dest, check_cancel)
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
