"""Offer bounded DNS address alternatives for an already validated CDN URL."""

import http.client
import ipaddress
import queue
import socket
import threading
import urllib.parse
import urllib.request


DNS_TIMEOUT = 0.75
MAX_ADDRESSES = 4
_DNS_SLOT = threading.BoundedSemaphore(1)
_DEFAULT_PORT = {"http": 80, "https": 443}


def _origin(url):
    parsed = urllib.parse.urlsplit(url)
    if parsed.scheme not in _DEFAULT_PORT or not parsed.hostname or parsed.username or parsed.password:
        return None
    port = parsed.port if parsed.port is not None else _DEFAULT_PORT[parsed.scheme]
    return parsed.scheme, parsed.hostname, port


def _uses_proxy(scheme, authority):
    try:
        proxies = urllib.request.getproxies()
        # Unknown generic proxy policy is a reason to leave destination selection to urllib.
        return bool(proxies.get("all") or (proxies.get(scheme) and not urllib.request.proxy_bypass(authority)))
    except (OSError, ValueError):
        return True


def _dns_records(host, port):
    # getaddrinfo has no timeout option. A slow system resolver may leave this worker
    # in flight, so the single slot prevents a new worker from piling up behind it.
    if not _DNS_SLOT.acquire(blocking=False):
        return ()
    result = queue.Queue(maxsize=1)

    def lookup():
        records = ()
        try:
            records = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM, proto=socket.IPPROTO_TCP)
        except OSError:
            pass
        finally:
            _DNS_SLOT.release()
            result.put(records)

    try:
        threading.Thread(target=lookup, daemon=True, name="CDN address lookup").start()
    except RuntimeError:
        _DNS_SLOT.release()
        return ()
    try:
        return result.get(timeout=DNS_TIMEOUT)
    except queue.Empty:
        return ()


def _public_addresses(records):
    addresses = []
    for family, _, _, _, endpoint in records:
        if family not in (socket.AF_INET, socket.AF_INET6) or not endpoint or "%" in endpoint[0]:
            continue
        try:
            address = ipaddress.ip_address(endpoint[0])
        except ValueError:
            continue
        if (address.version != (4 if family == socket.AF_INET else 6)
                or not address.is_global or address.is_multicast or address.is_reserved
                or getattr(address, "ipv4_mapped", None) is not None):
            continue
        if address not in addresses:
            addresses.append(address)
    # Keep the resolver's first candidate, but include the other address family
    # if available so probing two addresses can distinguish IPv4 and IPv6 paths.
    if addresses:
        other = next((index for index, address in enumerate(addresses) if address.version != addresses[0].version), None)
        if other is not None:
            addresses.insert(1, addresses.pop(other))
    return [str(address) for address in addresses]


def _connection_for(connection_class, origin, address):
    def build(host, **kwargs):
        connection = connection_class(host, **kwargs)
        if (connection.host.casefold(), connection.port) != origin[1:]:
            return connection
        dial = connection._create_connection

        def connect(endpoint, timeout, source_address):
            # Change only the socket endpoint. HTTP Host and HTTPS SNI still come
            # from the original HTTPConnection hostname and TLS context.
            return dial((address, endpoint[1]), timeout, source_address)

        connection._create_connection = connect
        return connection

    return build


class AddressUnavailable(Exception):
    """The chosen direct endpoint is unavailable under the current proxy policy."""


def _pin_request(request, origin, strict=False):
    if _origin(request.full_url) != origin:
        # Another validated origin can be selected by a normal server redirect.
        return False
    direct = (not request.has_proxy() and not getattr(request, "_tunnel_host", None)
              and not _uses_proxy(origin[0], request.host))
    if strict and not direct:
        raise AddressUnavailable
    return direct


class _AddressHTTPHandler(urllib.request.HTTPHandler):
    def __init__(self, origin, address, strict=False):
        super().__init__()
        self.origin = origin
        self.strict = strict
        self.build_connection = _connection_for(http.client.HTTPConnection, origin, address)

    def http_open(self, request):
        if not _pin_request(request, self.origin, self.strict):
            return super().http_open(request)
        return self.do_open(self.build_connection, request)


class _AddressHTTPSHandler(urllib.request.HTTPSHandler):
    def __init__(self, origin, address, strict=False):
        super().__init__()
        self.origin = origin
        self.strict = strict
        self.build_connection = _connection_for(http.client.HTTPSConnection, origin, address)

    def https_open(self, request):
        if not _pin_request(request, self.origin, self.strict):
            return super().https_open(request)
        return self.do_open(self.build_connection, request, context=self._context)


def address_openers(url, redirect_factory, *, limit=2, strict=False):
    """Return (DNS address, opener) pairs without replacing the URL or proxy policy."""
    try:
        origin = _origin(url)
    except ValueError:
        return []
    limit = min(MAX_ADDRESSES, limit)
    if origin is None or limit < 1 or _uses_proxy(origin[0], urllib.parse.urlsplit(url).netloc):
        return []
    scheme, host, port = origin
    addresses = _public_addresses(_dns_records(host, port))
    if len(addresses) < 2:
        return []
    handler = _AddressHTTPSHandler if scheme == "https" else _AddressHTTPHandler
    return [(address, urllib.request.build_opener(redirect_factory(), handler(origin, address, strict)))
            for address in addresses[:limit]]
