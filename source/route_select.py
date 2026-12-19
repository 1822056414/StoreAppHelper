"""Compare a few already verified candidate URLs with bounded byte-range probes."""

from dataclasses import dataclass, field, replace
import hashlib
from ipaddress import ip_address
from queue import Empty, Queue
from threading import Event, Thread
import time
from urllib.error import HTTPError
from urllib.parse import urlsplit
from urllib.request import Request

from range_transfer import RANGE_HEADER


SAMPLE_BYTES = 64 * 1024
MAX_ROUTES = 3
PROBE_WINDOW = 3.5
SOCKET_TIMEOUT = 2.0
MIN_ADVANTAGE = 0.10
FASTER_RATIO = 0.75


@dataclass(frozen=True)
class Route:
    url: str = field(repr=False)
    opener: object = field(repr=False)
    address: str = ""


@dataclass(frozen=True)
class ProbeResult:
    route: str
    elapsed: float
    sample_bytes: int
    total_size: int
    address: str = ""


@dataclass(frozen=True)
class _Sample:
    result: ProbeResult
    prefix_hash: bytes


class _ProbeStopped(Exception):
    pass


def _probe(route, validate_url, user_agent, check_running):
    url = route.url
    request = Request(url, headers={
        "User-Agent": user_agent,
        "Accept-Encoding": "identity",
        "Range": f"bytes=0-{SAMPLE_BYTES - 1}",
    })
    started = time.monotonic()
    check_running()
    try:
        with route.opener.open(request, timeout=SOCKET_TIMEOUT) as response:
            check_running()
            final_url = response.geturl()
            validated = urlsplit(validate_url(final_url))
            actual_scheme = urlsplit(final_url).scheme
            if validated.scheme != actual_scheme or (
                urlsplit(url).scheme == "https" and actual_scheme != "https"
            ):
                return None
            if response.getcode() != 206:
                return None
            encoding = response.headers.get("Content-Encoding", "identity").strip().lower()
            content_type = response.headers.get("Content-Type", "").strip().lower()
            if encoding != "identity" or content_type.startswith(("text/html", "multipart/")):
                return None
            content_range = response.headers.get("Content-Range", "").strip()
            match = RANGE_HEADER.fullmatch(content_range)
            if not match:
                return None
            start, end, total = map(int, match.groups())
            length = min(SAMPLE_BYTES, total)
            if start != 0 or not length or end != length - 1:
                return None
            body_length = response.headers.get("Content-Length")
            if body_length is not None and body_length.strip() != str(length):
                return None
            read = getattr(response, "read1", response.read)
            digest = hashlib.sha256()
            remaining = length
            while remaining:
                check_running()
                chunk = read(min(16 * 1024, remaining))
                if not chunk or len(chunk) > remaining:
                    return None
                digest.update(chunk)
                remaining -= len(chunk)
            check_running()
            if read(1):
                return None
            check_running()
            elapsed = time.monotonic() - started
            authority = f"{validated.scheme}://{validated.hostname}"
            try:
                address = str(ip_address(route.address)) if route.address else ""
            except ValueError:
                address = ""
            return _Sample(ProbeResult(authority, elapsed, length, total, address), digest.digest())
    except HTTPError as exc:
        exc.close()
        return None


def order_routes(routes, *, validate_url, user_agent, cancel, check_cancel, report=lambda _: None,
                 compatible=lambda _: None):
    """Return candidate routes in observed preference order.

    The caller must establish candidate package identity and supply a redirect-
    validating opener. Probe failures leave candidates eligible for retries;
    inconsistent successful responses are excluded. A lone route incurs no probe.
    The compatible callback receives only routes with matching probe data.
    """
    check_cancel()
    candidates = []
    identities = set()
    for route in routes:
        try:
            checked = validate_url(route.url)
        except Exception:
            # Validation exceptions here and in workers may come from the caller.
            continue
        identity = (checked, route.address)
        if identity not in identities:
            identities.add(identity)
            candidates.append(replace(route, url=checked))
    if len(candidates) < 2:
        return candidates

    deadline = time.monotonic() + PROBE_WINDOW
    stopped = Event()
    results = Queue()

    def check_running():
        if stopped.is_set() or cancel.is_set() or time.monotonic() >= deadline:
            raise _ProbeStopped

    def run(index, route):
        try:
            result = _probe(route, validate_url, user_agent, check_running)
        except Exception:
            result = None
        results.put((index, result))

    measured = {}
    count = min(MAX_ROUTES, len(candidates))
    try:
        # A blocking DNS lookup may outlast the socket timeout. Keep the time
        # budget for selection regardless, and stop workers between I/O calls.
        for index in range(count):
            Thread(target=run, args=(index, candidates[index]), daemon=True).start()
        for _ in range(count):
            while (remaining := deadline - time.monotonic()) > 0:
                check_cancel()
                try:
                    index, sample = results.get(timeout=min(remaining, 0.05))
                except Empty:
                    continue
                if sample is not None:
                    measured[index] = sample
                break
            else:
                break
        check_cancel()
    finally:
        stopped.set()
    if not measured:
        return candidates

    reference = measured[min(measured)]
    proven = [index for index in sorted(measured)
              if measured[index].result.total_size == reference.result.total_size and
              measured[index].prefix_hash == reference.prefix_hash]
    for index in proven:
        report(measured[index].result)
    fastest = min(proven, key=lambda index: measured[index].result.elapsed)
    first_time = reference.result.elapsed
    fastest_time = measured[fastest].result.elapsed
    if fastest_time <= first_time * FASTER_RATIO and first_time - fastest_time >= MIN_ADVANTAGE:
        proven.remove(fastest)
        proven.insert(0, fastest)
    for index in proven:
        compatible(candidates[index])
    unproven = [index for index in range(len(candidates)) if index not in measured]
    return [candidates[index] for index in proven + unproven]
