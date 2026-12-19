"""Microsoft Store helper. Standard library only; no shell string execution."""
from __future__ import annotations

import base64
import hashlib
import http.client
import json
import os
import platform
import re
import shutil
import subprocess
import tempfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
import zipfile
from collections import Counter
from dataclasses import dataclass, replace
from html.parser import HTMLParser
from pathlib import Path
from xml.etree import ElementTree as ET
from i18n import tr
import cdn_addresses
import download_state
import range_transfer
import route_select

RESOLVER = "https://store.rg-adguard.net/"
APP_VERSION = "2.7"
AGENT = f"StoreAppHelper/{APP_VERSION} (Windows)"
COPYRIGHT_YEAR = 2026
COPYRIGHT_OWNER = "1822056414"
PROJECT_URL = "https://github.com/1822056414/StoreAppHelper"
DOWNLOAD_CONNECTION_OPTIONS = (4, 8, 16)
DEFAULT_CONNECTIONS = DOWNLOAD_CONNECTION_OPTIONS[0]
EXTENSIONS = ("appx", "msix", "appxbundle", "msixbundle")
PACKAGE_RE = re.compile(
    r"^(?P<name>[A-Za-z0-9.-]+)_(?P<version>\d+\.\d+\.\d+\.\d+)_"
    r"(?P<arch>x64|x86|arm64|arm|neutral)_(?P<resource>[A-Za-z0-9.~\-]*)_"
    r"(?P<publisher>[A-Za-z0-9]+)\.(?P<ext>appx|msix|appxbundle|msixbundle)$", re.I
)
FRAMEWORK_PREFIXES = ("microsoft.vclibs.", "microsoft.ui.xaml.", "microsoft.net.native.",
                      "microsoft.windowsappruntime.", "microsoft.winjs.")


class AppError(Exception):
    pass


class Cancelled(AppError):
    pass


class ExpiredLink(AppError):
    def __init__(self, code):
        super().__init__(tr("下载链接失效或被拒绝（HTTP {code}），请重新解析后下载。", code=code))


class DownloadInterrupted(AppError):
    """A transfer failure for which an alternate approved route may help."""


class ManualRouteError(AppError):
    """The explicit route choice needs attention before a different route is used."""


class ManualRouteUnavailable(ManualRouteError):
    def __init__(self):
        super().__init__(tr("所选下载路线已不可用。请刷新路线列表后重新选择，或使用自动选择。"))


class ManualRouteExpired(ManualRouteError, ExpiredLink):
    def __init__(self):
        AppError.__init__(self, tr("所选路线的下载链接已失效。请重新解析安装包并选择路线。"))


@dataclass(frozen=True)
class RouteDescriptor:
    id: str
    label: str
    recommended: bool


def check_cancel(event):
    if event.is_set():
        raise Cancelled(tr("任务已取消。已完成的文件和可续传的进度已保留。"))


def product_id(value: str) -> str:
    value = value.strip()
    if re.fullmatch(r"[A-Za-z0-9]{12}", value):
        return value.upper()
    u = urllib.parse.urlsplit(value)
    host = (u.hostname or "").lower()
    if u.username or u.password:
        raise AppError(tr("商店链接不能包含用户名或密码。"))
    if u.scheme == "ms-windows-store" and u.netloc.lower() == "pdp":
        query = {k.lower(): v for k, v in urllib.parse.parse_qs(u.query).items()}
        candidate = query.get("productid", [""])[0]
        if re.fullmatch(r"[A-Za-z0-9]{12}", candidate):
            return candidate.upper()
    elif u.scheme in ("http", "https") and host in (
        "apps.microsoft.com", "www.microsoft.com", "microsoft.com", "apps.windows.com"
    ):
        # Accept modern /detail/id, /store/detail/name/id and legacy /store/apps/id.
        parts = urllib.parse.unquote(u.path).strip("/").split("/")
        if host in ("www.microsoft.com", "microsoft.com") and not any(
            p.lower() in ("store", "p") for p in parts
        ):
            raise AppError(tr("请使用微软商店应用详情页链接。"))
        for p in reversed(parts):
            if re.fullmatch(r"[A-Za-z0-9]{12}", p):
                return p.upper()
    raise AppError(tr("请输入微软商店应用链接或 12 位 Product ID，例如 9NBLGGH4QGHW。"))


def system_arch() -> str:
    raw = os.environ.get("PROCESSOR_ARCHITEW6432", os.environ.get("PROCESSOR_ARCHITECTURE", platform.machine())).lower()
    return {"amd64": "x64", "x86_64": "x64", "aarch64": "arm64", "i386": "x86"}.get(raw, raw)


def version_tuple(value):
    try:
        return tuple(int(x) for x in value.split("."))
    except ValueError as exc:
        raise AppError(tr("无效版本号：") + value) from exc


def supported_arches():
    arch = system_arch()
    return (arch, "x86") if arch in ("x64", "arm64") else (arch,)


def download_url(value: str, allow_http=False) -> str:
    """Only Microsoft delivery hosts; HTTP payloads require an expected digest."""
    u = urllib.parse.urlsplit(value)
    host = (u.hostname or "").lower()
    suffixes = ("delivery.mp.microsoft.com", "download.windowsupdate.com", "download.microsoft.com")
    try:
        port = u.port
    except ValueError as exc:
        raise AppError(tr("下载链接端口无效。")) from exc
    if (u.scheme not in ("http", "https") or u.username or u.password
            or port not in (None, 80, 443)
            or not any(host == s or host.endswith("." + s) for s in suffixes)):
        raise AppError(tr("已拒绝非微软下载服务器的链接。"))
    payload_hosts = ("dl.delivery.mp.microsoft.com", "download.windowsupdate.com")
    scheme = "http" if (allow_http and u.scheme == "http" and any(host == s or host.endswith("." + s) for s in payload_hosts)) else "https"
    return urllib.parse.urlunsplit((scheme, host, u.path, u.query, ""))


class SafeRedirect(urllib.request.HTTPRedirectHandler):
    def __init__(self, allow_http=False):
        super().__init__()
        self.allow_http = allow_http

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        scheme = urllib.parse.urlsplit(newurl).scheme
        if scheme != "https" and (not self.allow_http or urllib.parse.urlsplit(req.full_url).scheme == "https"):
            raise AppError(tr("已拒绝降级到 HTTP 的下载重定向。"))
        return super().redirect_request(req, fp, code, msg, headers, download_url(newurl, self.allow_http))


class ResolverRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        u = urllib.parse.urlsplit(newurl)
        if u.scheme != "https" or u.hostname != "store.rg-adguard.net":
            raise AppError(tr("解析服务发生了未预期的重定向。"))
        return super().redirect_request(req, fp, code, msg, headers, newurl)


@dataclass(frozen=True)
class Package:
    filename: str
    url: str
    name: str
    version: str
    arch: str
    resource: str
    publisher: str
    ext: str
    sha1: str = ""
    size: str = ""
    alternate_urls: tuple[str, ...] = ()

    @property
    def bundle(self):
        return self.ext.endswith("bundle")

    @property
    def framework_hint(self):
        return self.name.lower().startswith(FRAMEWORK_PREFIXES)

    @property
    def application_candidate(self):
        return not self.framework_hint and (self.bundle or not self.resource)


class LinksParser(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.rows = []
        self.cells = []
        self.links = []
        self.cell = None
        self.link = None

    def handle_starttag(self, tag, attrs):
        if tag == "tr":
            self.cells, self.links = [], []
        elif tag == "td":
            self.cell = []
        elif tag == "a":
            self.link = [dict(attrs).get("href", ""), []]

    def handle_data(self, data):
        if self.cell is not None:
            self.cell.append(data)
        if self.link is not None:
            self.link[1].append(data)

    def handle_endtag(self, tag):
        if tag == "a" and self.link is not None:
            self.links.append((self.link[0], "".join(self.link[1]).strip()))
            self.link = None
        elif tag == "td" and self.cell is not None:
            self.cells.append("".join(self.cell).strip())
            self.cell = None
        elif tag == "tr":
            self.rows.append((self.links[:], self.cells[:]))
            self.links, self.cells = [], []


def parse_packages(html: str) -> list[Package]:
    if "cf-chl-" in html or "Just a moment..." in html:
        raise AppError(tr("解析服务要求浏览器验证。请在浏览器完成解析后导入结果 HTML，或选择已下载的本地安装包。"))
    parser = LinksParser()
    parser.feed(html)
    packages = {}
    rejected = 0
    for links, cells in parser.rows:
        for url, name in links:
            match = PACKAGE_RE.fullmatch(name)
            if not match:
                continue
            try:
                url = download_url(url, allow_http=True)
            except AppError:
                rejected += 1
                continue
            data = match.groupdict()
            data["ext"] = data["ext"].lower()
            data["arch"] = data["arch"].lower()
            sha = next((c.lower() for c in cells if re.fullmatch(r"[a-fA-F0-9]{40}", c)), "")
            size = next((c for c in reversed(cells) if re.fullmatch(r"[\d., ]+\s*(?:B|KB|MB|GB|KiB|MiB|GiB)", c, re.I)), "")
            key = name.casefold()
            previous = packages.get(key)
            if previous is None or (sha and not previous.sha1):
                packages[key] = Package(name, url, **data, sha1=sha, size=size)
            elif (sha and sha == previous.sha1 and len(previous.alternate_urls) < 5
                  and url not in (previous.url, *previous.alternate_urls)):
                packages[key] = replace(previous, alternate_urls=(*previous.alternate_urls, url))
    if not packages:
        extra = tr("（已拦截非微软下载链接）") if rejected else ""
        raise AppError(tr("未找到可用的 APPX/MSIX 安装包") + extra + tr("。可能是服务限流、地区限制、应用已下架，或该应用只提供 EXE/MSI。"))
    return sorted(packages.values(), key=lambda p: (p.name.lower(), version_tuple(p.version), p.arch), reverse=True)


def resolve(value, ring="Retail", cancel=None):
    pid = product_id(value)
    if ring not in ("Retail", "RP"):
        raise AppError(tr("不支持的发布通道。"))
    if cancel is not None:
        check_cancel(cancel)
    body = urllib.parse.urlencode({"type": "ProductId", "url": pid, "ring": ring, "lang": "en-US"}).encode()
    req = urllib.request.Request(RESOLVER + "api/GetFiles", data=body, headers={
        "User-Agent": AGENT, "Content-Type": "application/x-www-form-urlencoded", "Referer": RESOLVER
    })
    try:
        with urllib.request.build_opener(ResolverRedirect()).open(req, timeout=45) as response:
            raw = response.read(8 * 1024 * 1024 + 1)
            if len(raw) > 8 * 1024 * 1024:
                raise AppError(tr("解析结果过大。"))
    except urllib.error.HTTPError as exc:
        if exc.code in (403, 429, 503):
            raise AppError(tr("解析服务暂时限制自动请求（HTTP {code}）。请在浏览器解析后导入结果 HTML；已下载的文件可直接在“安装 / 更新”中选择。", code=exc.code)) from exc
        raise AppError(tr("解析服务返回 HTTP {code}，请稍后重试。", code=exc.code)) from exc
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        raise AppError(tr("无法连接解析服务，请检查网络后重试。") + str(exc)) from exc
    if cancel is not None:
        check_cancel(cancel)
    return parse_packages(raw.decode("utf-8-sig", errors="replace"))


def candidates(packages, arch):
    return [p for p in packages if p.application_candidate and (p.bundle or p.arch in (arch, "neutral"))]


def recommended(packages, arch):
    options = candidates(packages, arch)
    if len({(p.name.lower(), p.publisher.lower()) for p in options}) != 1:
        return None
    return max(options, key=lambda p: (version_tuple(p.version), p.bundle, p.arch == arch), default=None)


def human_bytes(n):
    for unit in ("B", "KB", "MB", "GB"):
        if n < 1024 or unit == "GB":
            return f"{n:.1f} {unit}"
        n /= 1024


def expected_sha1(package):
    return package.sha1.lower() if re.fullmatch(r"[a-fA-F0-9]{40}", package.sha1) else ""


def package_key(package):
    identity = expected_sha1(package)
    if not identity:
        identity = download_url(package.url)
    return download_state.key_for(package.filename.casefold(), identity)


def file_digests(path, cancel):
    sha1, sha256 = hashlib.sha1(), hashlib.sha256()
    with path.open("rb") as stream:
        while chunk := stream.read(1024 * 1024):
            check_cancel(cancel)
            sha1.update(chunk)
            sha256.update(chunk)
    return sha1.hexdigest(), sha256.hexdigest()


def _download_ranges(package, url, dest, cache_dir, cancel, emit, opener, sha1, *,
                     max_connections=DEFAULT_CONNECTIONS, alternates=()):
    part = dest.with_name(dest.name + "." + uuid.uuid4().hex + ".part")

    def progress(done, total):
        emit("progress", (package.filename, done, total))

    def started(workers, resumed, total):
        if workers > 1:
            emit("log", tr("并行分段下载 · {workers} 个连接", workers=workers))
        if resumed:
            emit("log", tr("已恢复下载 · 保留 {size}", size=human_bytes(resumed)))

    def assembling():
        message = tr("正在合并分段并校验安装包…")
        emit("download_status", message)
        emit("log", message)

    def sources_started(count):
        if count > 1:
            emit("log", tr("多路线分段下载 · {count} 条路线", count=count))

    try:
        ranged = range_transfer.download(
            url, part, sha1=sha1, cache_dir=cache_dir, cancel=cancel, opener=opener,
            validate_url=lambda value: download_url(value, allow_http=bool(sha1)),
            user_agent=AGENT, progress=progress, started=started,
            check_cancel=lambda: check_cancel(cancel), assembling=assembling,
            max_connections=max_connections, alternates=alternates, sources_started=sources_started,
        )
        if not ranged:
            return None
        digest, sha256 = file_digests(part, cancel)
        if sha1 and digest != sha1:
            range_transfer.discard(cache_dir)
            raise AppError(tr("安装包 SHA-1 与解析结果不一致，已停止。请重新解析。"))
        if not zipfile.is_zipfile(part):
            range_transfer.discard(cache_dir)
            raise AppError(tr("下载内容不是有效的 APPX/MSIX 包。"))
        check_cancel(cancel)
        os.replace(part, dest)
        range_transfer.discard(cache_dir)
        return dest, sha256
    except range_transfer.RangeDiskSpaceError as exc:
        raise AppError(tr("下载目录剩余空间不足。")) from exc
    except urllib.error.HTTPError as exc:
        if exc.code in (401, 403, 404, 410):
            raise ExpiredLink(exc.code) from exc
        raise DownloadInterrupted(tr("分段下载中断。已保留进度，请重试。")) from exc
    except (range_transfer.RangeTransferError, urllib.error.URLError, TimeoutError,
            ConnectionError, http.client.HTTPException) as exc:
        raise DownloadInterrupted(tr("分段下载中断。已保留进度，请重试。")) from exc
    finally:
        part.unlink(missing_ok=True)


def _route_candidates(package, url, opener, redirect_factory, sha1, *, strict=False):
    primary = route_select.Route(url, opener)
    routes = [primary]
    original_scheme = urllib.parse.urlsplit(url).scheme
    if sha1:
        for candidate in package.alternate_urls:
            if original_scheme == "https" and urllib.parse.urlsplit(candidate).scheme != "https":
                continue
            normalized = download_url(candidate, allow_http=original_scheme == "http")
            if normalized not in [item.url for item in routes]:
                routes.append(route_select.Route(normalized, opener))
            if len(routes) >= route_select.MAX_ROUTES:
                return routes
    address_options = {"strict": True} if strict else {}
    for address, pinned in cdn_addresses.address_openers(
        url, redirect_factory, limit=route_select.MAX_ROUTES - len(routes), **address_options,
    ):
        routes.append(route_select.Route(url, pinned, address))
    return routes


def _route_label(route):
    parsed = urllib.parse.urlsplit(route.url)
    suffix = f" ({route.address})" if route.address else ""
    return f"{parsed.scheme.upper()} {parsed.hostname}{suffix}"


def _identified_routes(package, routes):
    package_id = package_key(package)
    signed = bool(expected_sha1(package))
    bases = [urllib.parse.urlsplit(route.url)._replace(query="").geturl() for route in routes]
    counts = Counter(zip(bases, (route.address for route in routes)))
    for route, base in zip(routes, bases):
        if signed and counts[base, route.address] == 1:
            identity, scope = base, "stable"
        else:
            identity, scope = route.url, "exact"
        yield download_state.key_for("route", package_id, scope, identity, route.address), route


def _download_target(package):
    if not PACKAGE_RE.fullmatch(package.filename):
        raise AppError(tr("安装包文件名不合法。"))
    sha1 = expected_sha1(package)
    if urllib.parse.urlsplit(package.url).scheme == "http" and not sha1:
        raise AppError(tr("此 HTTP 分发地址缺少预期 SHA-1，请重新在线解析或导入包含校验值的结果 HTML。"))
    url = download_url(package.url, allow_http=bool(sha1))
    allow_http = bool(sha1) and url.startswith("http:")

    def redirect_factory():
        return SafeRedirect(allow_http=allow_http)

    return url, sha1, redirect_factory


def _order_routes(routes, cancel, sha1):
    compatible = []
    ordered = route_select.order_routes(
        routes, validate_url=lambda value: download_url(value, allow_http=bool(sha1)),
        user_agent=AGENT, cancel=cancel, check_cancel=lambda: check_cancel(cancel),
        compatible=compatible.append,
    )
    return ordered, compatible


def available_routes(package, cancel, *, test=False):
    """Describe current allowed routes without presenting signed URLs to the caller."""
    check_cancel(cancel)
    url, sha1, redirect_factory = _download_target(package)
    opener = urllib.request.build_opener(redirect_factory())
    routes = _route_candidates(package, url, opener, redirect_factory, sha1, strict=True)
    check_cancel(cancel)
    identifiers = {(route.url, route.address): key for key, route in _identified_routes(package, routes)}
    labels = [_route_label(route) for route in routes]
    label_counts = Counter(labels)
    label_by_route = {(route.url, route.address): (f"{label} · {index + 1}" if label_counts[label] > 1 else label)
                      for index, (route, label) in enumerate(zip(routes, labels))}
    ordered, compatible = _order_routes(routes, cancel, sha1) if test else (routes, [])
    return [RouteDescriptor(identifiers[route.url, route.address], label_by_route[route.url, route.address],
                            bool(compatible) and index == 0) for index, route in enumerate(ordered)]


def _download_on_routes(package, url, dest, cache_dir, cancel, emit, opener, redirect_factory, sha1, discover_routes,
                        route_choice, max_connections):
    routes = (_route_candidates(package, url, opener, redirect_factory, sha1, strict=route_choice is not None)
              if discover_routes else [route_select.Route(url, opener)])
    compatible = []
    if route_choice is not None:
        chosen = next((route for key, route in _identified_routes(package, routes) if route_choice == key), None)
        if chosen is None:
            raise ManualRouteUnavailable()
        routes = [chosen]
        message = tr("已选择手动下载路线 · {route}", route=_route_label(chosen))
        emit("download_status", message)
        emit("log", message)
    elif len(routes) > 1:
        emit("download_status", tr("正在测试微软下载路线…"))
        routes, compatible = _order_routes(routes, cancel, sha1)
        if compatible:
            emit("log", tr("已选择微软下载路线 · {route}", route=_route_label(routes[0])))
        else:
            emit("log", tr("未找到更合适的微软下载路线，使用原下载地址。"))
    expired = failure = None
    for index, route in enumerate(routes):
        check_cancel(cancel)
        if index:
            message = tr("当前下载路线中断，正在尝试备用路线 · {route}", route=_route_label(route))
            emit("download_status", message)
            emit("log", message)
        if urllib.parse.urlsplit(route.url).scheme == "http":
            emit("log", tr("使用微软 HTTP 分发地址，完成后核对解析结果中的 SHA-1；安装时由 Windows 校验签名。"))
        try:
            alternates = ()
            if sha1 and route_choice is None and index == 0 and compatible:
                alternates = tuple((alt.url, alt.opener) for alt in compatible if alt != route)
            result = _download_ranges(
                package, route.url, dest, cache_dir, cancel, emit, route.opener, sha1,
                max_connections=max_connections, alternates=alternates,
            )
            if result is None:
                emit("log", tr("无法使用可验证的分段下载，已切换为普通下载。"))
                result = _download_single(package, route.url, dest, cancel, emit, route.opener, sha1)
                if cache_dir.is_dir():
                    range_transfer.discard(cache_dir)
        except ExpiredLink as exc:
            if route_choice is not None:
                raise ManualRouteExpired() from exc
            expired = exc
            continue
        except DownloadInterrupted as exc:
            if route_choice is not None:
                raise ManualRouteError(tr("所选下载路线中断。已保留进度，请重试、刷新路线列表或使用自动选择。")) from exc
            failure = exc
            continue
        except cdn_addresses.AddressUnavailable as exc:
            raise ManualRouteUnavailable() from exc
        emit("source_host", urllib.parse.urlsplit(route.url).hostname)
        return result
    if expired or failure:
        raise expired or failure
    raise AppError(tr("已拒绝非微软下载服务器的链接。"))


def download(package, folder, cancel, emit, opener=None, *, cache_root=None, route_choice=None,
             max_connections=DEFAULT_CONNECTIONS):
    folder = Path(folder)
    url, sha1, redirect_factory = _download_target(package)
    folder.mkdir(parents=True, exist_ok=True)
    dest = folder / package.filename
    discover_routes = opener is None
    opener = opener or urllib.request.build_opener(redirect_factory())

    if cache_root is None and route_choice is None and max_connections == DEFAULT_CONNECTIONS:
        if url.startswith("http:"):
            emit("log", tr("使用微软 HTTP 分发地址，完成后核对解析结果中的 SHA-1；安装时由 Windows 校验签名。"))
        return _download_single(package, url, dest, cancel, emit, opener, sha1)

    key = package_key(package)
    cache_root = Path(cache_root) if cache_root is not None else folder / download_state.CACHE_NAME
    cache_dir = cache_root / "parts" / key
    try:
        with download_state.locked(cache_root / "locks" / (key + ".lock")):
            check_cancel(cancel)
            if sha1 and dest.is_file() and not dest.is_symlink():
                digest, sha256 = file_digests(dest, cancel)
                if digest == sha1 and zipfile.is_zipfile(dest):
                    emit("log", tr("下载已完成的安装包已复用：{filename}", filename=package.filename))
                    return dest, sha256
            return _download_on_routes(package, url, dest, cache_dir, cancel, emit, opener,
                                       redirect_factory, sha1, discover_routes, route_choice, max_connections)
    except download_state.DownloadBusy as exc:
        raise AppError(tr("同一安装包正在另一个窗口下载，请等待后重试。")) from exc


def _download_single(package, url, dest, cancel, emit, opener, expected_digest):
    folder = dest.parent
    for attempt in range(3):
        check_cancel(cancel)
        part = folder / (package.filename + "." + uuid.uuid4().hex + ".part")
        try:
            req = urllib.request.Request(url, headers={"User-Agent": AGENT, "Accept-Encoding": "identity"})
            with opener.open(req, timeout=30) as response, part.open("xb") as out:
                download_url(response.geturl(), allow_http=bool(expected_digest))
                if getattr(response, "status", 200) != 200 or response.headers.get("Content-Range"):
                    raise DownloadInterrupted(tr("下载不完整，请重试。"))
                length = response.headers.get("Content-Length", "")
                total = int(length) if length.isdigit() else 0
                if total and shutil.disk_usage(folder).free < total + 32 * 1024 * 1024:
                    raise AppError(tr("下载目录剩余空间不足。"))
                if "text/html" in response.headers.get("Content-Type", "").lower():
                    raise AppError(tr("服务器返回了网页，而非安装包。请重新解析获取有效链接。"))
                sha1, sha256 = hashlib.sha1(), hashlib.sha256()
                done, last = 0, 0.0
                while True:
                    check_cancel(cancel)
                    chunk = response.read(256 * 1024)
                    if not chunk:
                        break
                    out.write(chunk)
                    sha1.update(chunk)
                    sha256.update(chunk)
                    done += len(chunk)
                    now = time.monotonic()
                    if now - last >= .15:
                        emit("progress", (package.filename, done, total))
                        last = now
                if not done or (total and done != total):
                    raise DownloadInterrupted(tr("下载不完整，请重试。"))
            check_cancel(cancel)
            if package.sha1 and sha1.hexdigest() != package.sha1.lower():
                raise AppError(tr("安装包 SHA-1 与解析结果不一致，已停止。请重新解析。"))
            if not zipfile.is_zipfile(part):
                raise AppError(tr("下载内容不是有效的 APPX/MSIX 包。"))
            os.replace(part, dest)
            emit("progress", (package.filename, done, total or done))
            return dest, sha256.hexdigest()
        except urllib.error.HTTPError as exc:
            if exc.code in (401, 403, 404, 410):
                raise ExpiredLink(exc.code) from exc
            if attempt == 2:
                raise DownloadInterrupted(tr("下载服务器返回 HTTP {code}。", code=exc.code)) from exc
        except (urllib.error.URLError, TimeoutError, ConnectionError, http.client.IncompleteRead) as exc:
            if attempt == 2:
                raise DownloadInterrupted(tr("下载失败：") + str(exc)) from exc
        finally:
            part.unlink(missing_ok=True)
        emit("log", tr("网络暂时异常，准备第 {attempt} 次尝试…", attempt=attempt + 2))
        if cancel.wait(1 + attempt):
            check_cancel(cancel)


def xml_from_zip(archive, name):
    try:
        info = archive.getinfo(name)
        if info.file_size > 4 * 1024 * 1024:
            raise AppError(tr("包清单超过大小限制。"))
        raw = archive.read(info)
        if b"<!DOCTYPE" in raw.upper() or b"<!ENTITY" in raw.upper():
            raise AppError(tr("包清单含有不允许的 XML 声明。"))
        return ET.fromstring(raw)
    except (KeyError, ET.ParseError, zipfile.BadZipFile) as exc:
        raise AppError(tr("安装包清单缺失或已损坏：") + name) from exc


@dataclass
class Manifest:
    name: str
    version: str
    publisher: str
    arch: str
    framework: bool
    dependencies: list[dict]
    minimums: list[str]
    resource: bool = False


def read_manifest(path, arch):
    try:
        with zipfile.ZipFile(path) as archive:
            if "AppxMetadata/AppxBundleManifest.xml" in archive.namelist():
                bundle = xml_from_zip(archive, "AppxMetadata/AppxBundleManifest.xml")
                options = [p for p in bundle.findall("{*}Packages/{*}Package")
                           if p.get("Type") == "application" and p.get("IsStub", "false").lower() != "true"
                           and p.get("Architecture", "neutral") in (arch, "neutral")]
                if not options:
                    raise AppError(tr("该捆绑包不包含 {arch} 的完整应用，不能用于当前目标架构。", arch=arch))
                selected = max(options, key=lambda p: p.get("Architecture") == arch)
                entry = selected.get("FileName", "").replace("\\", "/")
                info = archive.getinfo(entry)
                # Stream to a temporary file; never extract archive-controlled paths.
                if shutil.disk_usage(tempfile.gettempdir()).free < info.file_size + 32 * 1024 * 1024:
                    raise AppError(tr("磁盘空间不足，无法读取捆绑包清单。"))
                with tempfile.TemporaryFile() as stream:
                    with archive.open(info) as src:
                        shutil.copyfileobj(src, stream, 256 * 1024)
                    stream.seek(0)
                    with zipfile.ZipFile(stream) as nested:
                        root = xml_from_zip(nested, "AppxManifest.xml")
                outer_identity = bundle.find("{*}Identity")
            else:
                root = xml_from_zip(archive, "AppxManifest.xml")
                outer_identity = None
    except (OSError, KeyError, zipfile.BadZipFile) as exc:
        raise AppError(tr("无法读取安装包：") + str(exc)) from exc
    identity = root.find("{*}Identity")
    if identity is None:
        raise AppError(tr("安装包缺少 Identity。"))
    if (not re.fullmatch(r"[A-Za-z0-9.-]{3,50}", identity.get("Name", ""))
            or not re.fullmatch(r"\d+\.\d+\.\d+\.\d+", identity.get("Version", ""))
            or not identity.get("Publisher")):
        raise AppError(tr("安装包身份、版本或发布者不完整。"))
    if outer_identity is not None and (identity.get("Name"), identity.get("Publisher")) != (
        outer_identity.get("Name"), outer_identity.get("Publisher")
    ):
        raise AppError(tr("捆绑包与内部应用的身份不一致。"))
    a = identity.get("ProcessorArchitecture", "neutral").lower()
    if a not in (arch, "neutral"):
        raise AppError(tr("安装包架构不匹配：") + a)
    dependencies = []
    for d in root.findall("{*}Dependencies/{*}PackageDependency"):
        dependencies.append({"name": d.get("Name", ""), "publisher": d.get("Publisher", ""),
                             "version": d.get("MinVersion", "0.0.0.0"), "arch": d.get("ProcessorArchitecture", a).lower()})
    mins = [d.get("MinVersion", "0.0.0.0") for d in root.findall("{*}Dependencies/{*}TargetDeviceFamily")
            if d.get("Name") in ("Windows.Universal", "Windows.Desktop")]
    return Manifest(identity.get("Name", ""), identity.get("Version", "0.0.0.0"), identity.get("Publisher", ""), a,
                    root.findtext("{*}Properties/{*}Framework", "false").lower() == "true", dependencies, mins,
                    root.findtext("{*}Properties/{*}ResourcePackage", "false").lower() == "true")


def dependency_candidate(packages, dep, target_arch):
    arch = dep["arch"] if dep["arch"] != "neutral" else target_arch
    choices = [p for p in packages if p.name.lower() == dep["name"].lower()
               and not p.bundle and not p.resource and p.arch in (arch, "neutral")
               and version_tuple(p.version) >= version_tuple(dep["version"])]
    return max(choices, key=lambda p: (version_tuple(p.version), p.arch == arch), default=None)


def ps_command(script):
    if os.name != "nt":
        raise AppError(tr("安装功能仅支持 Windows。"))
    root = Path(os.environ.get("SystemRoot", r"C:\Windows"))
    executable = root / "System32/WindowsPowerShell/v1.0/powershell.exe"
    if os.environ.get("PROCESSOR_ARCHITEW6432"):
        executable = root / "Sysnative/WindowsPowerShell/v1.0/powershell.exe"
    if not executable.exists():
        raise AppError(tr("未找到 Windows PowerShell 5.1。"))
    prefix = "$ErrorActionPreference='Stop'; $ProgressPreference='SilentlyContinue'; [Console]::OutputEncoding=New-Object System.Text.UTF8Encoding; "
    encoded = base64.b64encode((prefix + script).encode("utf-16le")).decode("ascii")
    return [str(executable), "-NoLogo", "-NoProfile", "-NonInteractive", "-EncodedCommand", encoded]


def json_expression(data):
    # Data are decoded as JSON, never interpolated into PowerShell source.
    encoded = base64.b64encode(json.dumps(data, ensure_ascii=True).encode()).decode()
    return f"([Text.Encoding]::UTF8.GetString([Convert]::FromBase64String('{encoded}')) | ConvertFrom-Json)"


def install_script(main, deps, manifest, hashes, force_shutdown=False):
    payload = {"main": str(Path(main).resolve()), "deps": [str(Path(p).resolve()) for p in deps],
               "name": manifest.name, "version": manifest.version, "publisher": manifest.publisher,
               "hashes": [{"path": str(Path(p).resolve()), "sha256": digest} for p, digest in hashes.items()]}
    script = "$p=" + json_expression(payload) + r""";
try {
    foreach ($f in $p.hashes) {
        $stream = [IO.File]::OpenRead([string]$f.path)
        $sha = [Security.Cryptography.SHA256]::Create()
        try { $digest = [BitConverter]::ToString($sha.ComputeHash($stream)).Replace('-','') }
        finally { $sha.Dispose(); $stream.Dispose() }
        if ($digest -ne $f.sha256) {
            throw ('文件在检查后发生变化: ' + $f.path)
        }
    }
    $existing = Get-AppxPackage -Name $p.name | Where-Object {
        $_.Name -eq $p.name -and $_.Publisher -eq $p.publisher -and
        [version]$_.Version -ge [version]$p.version -and $_.Status -eq 'Ok'
    }
    if ($existing) { Write-Output 'ALREADY_INSTALLED'; exit 0 }
    $options = @{Path=[string]$p.main; ErrorAction='Stop'}
    if ((Get-Command Add-AppxPackage).Parameters.ContainsKey('StubPackageOption')) {
        $options.StubPackageOption = 'InstallFull'
    }
    if (@($p.deps).Count -gt 0) { $options.DependencyPath = [string[]]$p.deps }
    # SHUTDOWN_OPTION
    Add-AppxPackage @options
    $verified = Get-AppxPackage -Name $p.name | Where-Object {
        $_.Name -eq $p.name -and $_.Publisher -eq $p.publisher -and
        [version]$_.Version -ge [version]$p.version -and $_.Status -eq 'Ok'
    }
    if (-not $verified) { throw '安装命令返回后未找到正常注册的应用。' }
    Write-Output 'INSTALL_VERIFIED'
} catch {
    Write-Output ($_ | Out-String)
    exit 1
}
"""
    shutdown_option = "$options.ForceApplicationShutdown = $true" if force_shutdown else "# Keep running applications open."
    return script.replace("# SHUTDOWN_OPTION", shutdown_option)


def install_packages(main, deps, manifest, hashes, emit, force_shutdown=False):
    if manifest.arch not in (*supported_arches(), "neutral"):
        raise AppError(tr("当前电脑与下载目标架构不同，请选择“仅下载”。"))
    if manifest.minimums:
        win = platform.win32_ver()[1]
        if win and version_tuple(win) < min(version_tuple(v) for v in manifest.minimums):
            raise AppError(tr("当前 Windows 版本低于应用清单要求，请升级系统或选择更早的安装包。"))
    if force_shutdown:
        emit("log", tr("本次已启用强制关闭：由 Windows 关闭目标应用及占用相关依赖的应用。"))
    emit("installing", tr("Windows 正在验证签名并部署应用，请等待完成…"))
    result = subprocess.run(ps_command(install_script(main, deps, manifest, hashes, force_shutdown=force_shutdown)), capture_output=True,
                            encoding="utf-8", errors="replace", creationflags=subprocess.CREATE_NO_WINDOW)
    output = (result.stdout + "\n" + result.stderr).strip()
    emit("log", output)
    if result.returncode != 0:
        raise AppError(installation_hint(output, force_shutdown=force_shutdown))
    if not any(marker in output for marker in ("INSTALL_VERIFIED", "ALREADY_INSTALLED")):
        raise AppError(tr("未收到安装验证结果，请检查日志。"))
    return tr("已存在相同或更高版本，无需重复安装。") if "ALREADY_INSTALLED" in output else tr("安装成功，已核对应用注册状态。")


def installation_hint(output, force_shutdown=False):
    codes = {
        "0x80073cf3": tr("缺少依赖或依赖版本不兼容，请补充相应依赖包，或重新解析下载。"),
        "0x80073d02": (tr("Windows 已尝试强制关闭相关应用，但仍有文件被占用。请查看日志列出的应用，保存工作并退出后重试。")
                       if force_shutdown else tr("目标应用或依赖正在运行。请保存工作后关闭，或勾选“安装时强制关闭”再重试。")),
        "0x80073d06": tr("系统中已有更高版本，请使用已安装的版本。"),
        "0x800b0109": tr("签名证书不受信任，已停止安装。请使用微软商店版本。"),
        "0x80073cff": tr("系统策略不允许此类安装，请由设备管理员检查策略。"),
        "0x80070005": tr("访问被拒绝，请检查设备的安装权限或联系管理员。"),
        "0x80073cfd": tr("Windows 版本或设备条件不符合应用要求。"),
    }
    for code, message in codes.items():
        if code in output.lower():
            return tr("安装失败（{code}）：{message}", code=code, message=message)
    return tr("安装未完成。详细原因见日志；授权、设备策略或服务不可用也可能导致失败。")


def offline_workflow(main, packages, target, arch, install, cancel, emit, installed=None, force_shutdown=False,
                     *, refresh=None, route_choice=None, max_connections=DEFAULT_CONNECTIONS):
    if install and arch != system_arch():
        raise AppError(tr("目标架构与当前电脑不同，只能下载，不能在本机安装。"))
    target = Path(target)
    job_key = download_state.key_for("store", package_key(main), arch)
    try:
        with download_state.job_folder(target, job_key) as folder:
            return _offline_to_folder(main, packages, folder, arch, install, cancel, emit, installed, force_shutdown,
                                      refresh, route_choice, max_connections)
    except download_state.DownloadBusy as exc:
        raise AppError(tr("同一安装包正在另一个窗口下载，请等待后重试。")) from exc


def _offline_to_folder(main, packages, folder, arch, install, cancel, emit, installed, force_shutdown,
                       refresh, route_choice, max_connections):
    emit("folder", str(folder))
    cache_root = folder.parent / download_state.CACHE_NAME
    hashes, paths, visited, visiting, records = {}, [], {}, set(), []
    fresh = None

    def fetch_file(package, choice):
        nonlocal fresh

        def transfer(item):
            source_host = urllib.parse.urlsplit(item.url).hostname

            def events(kind, data):
                nonlocal source_host
                if kind == "source_host":
                    source_host = data
                else:
                    emit(kind, data)

            route_options = {"route_choice": choice} if choice is not None else {}
            if max_connections != DEFAULT_CONNECTIONS:
                route_options["max_connections"] = max_connections
            return download(item, folder, cancel, events, cache_root=cache_root, **route_options), source_host

        def match(candidate):
            return (candidate.filename.casefold() == package.filename.casefold()
                    and expected_sha1(candidate) == expected_sha1(package))

        if fresh is not None:
            package = next((candidate for candidate in fresh if match(candidate)), package)
        try:
            return transfer(package)
        except ExpiredLink:
            if refresh is None or fresh is not None:
                raise
            check_cancel(cancel)
            emit("log", tr("正在刷新失效的微软下载链接…"))
            fresh = list(refresh())
            replacement = next((candidate for candidate in fresh if match(candidate)), None)
            if replacement is None or (replacement.url, replacement.alternate_urls) == (package.url, package.alternate_urls):
                raise
            return transfer(replacement)

    def fetch(package, requirement=None):
        check_cancel(cancel)
        if package.filename in visiting:
            raise AppError(tr("发现循环依赖，已停止。"))
        if package.filename in visited:
            path, manifest = visited[package.filename]
        else:
            if len(visited) + len(visiting) >= 80:
                raise AppError(tr("依赖数量超出限制。"))
            emit("log", tr("正在下载 ") + package.filename)
            (path, digest), source_host = fetch_file(package, route_choice if requirement is None else None)
            manifest_arch = requirement["arch"] if requirement and requirement["arch"] != "neutral" else arch
            manifest = read_manifest(path, manifest_arch)
            if manifest.name.lower() != package.name.lower():
                raise AppError(tr("安装包清单身份与所选文件不一致。"))
            if not package.bundle and version_tuple(manifest.version) != version_tuple(package.version):
                raise AppError(tr("安装包清单版本与文件名不一致。"))
            if requirement is None and manifest.framework:
                raise AppError(tr("所选文件是运行库，请选择应用主包。"))
            hashes[path] = digest
            visiting.add(package.filename)
            for dep in manifest.dependencies:
                if installed is not None:
                    from local_ops import installed_dependency
                    dep_arch = manifest.arch if manifest.arch != "neutral" else arch
                    if installed_dependency(dep, installed, dep_arch):
                        emit("log", tr("本机已满足依赖：") + dep["name"])
                        continue
                child = dependency_candidate(packages, dep, arch)
                if child is None:
                    raise AppError(tr("解析结果缺少依赖 {name} ≥ {version}。完整下载的文件已保留；请补充依赖包，或在“安装 / 更新”中检查已下载的主包。", name=dep['name'], version=dep['version']))
                fetch(child, dep)
            visiting.remove(package.filename)
            visited[package.filename] = path, manifest
            paths.append(path)
            records.append({"file": path.name, "name": manifest.name, "version": manifest.version,
                            "publisher": manifest.publisher, "sha256": digest, "source_host": source_host})
        if requirement is not None:
            if (not manifest.framework or manifest.name.lower() != requirement["name"].lower()
                    or version_tuple(manifest.version) < version_tuple(requirement["version"])
                    or (requirement["publisher"] and manifest.publisher != requirement["publisher"])):
                raise AppError(tr("依赖包的身份、发布者或版本不符合清单要求：") + package.filename)
        return path, manifest

    main_path, manifest = fetch(main)
    report = {"main": main_path.name, "target_arch": arch, "packages": records,
              "note": "SHA256 records local file integrity; Windows validates publisher signatures during deployment."}
    (folder / "download-report.json").write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    emit("log", tr("主包与 {count} 个依赖下载完成。SHA-256 清单已保存。", count=len(paths) - 1))
    check_cancel(cancel)
    if install:
        return install_packages(main_path, [p for p in paths if p != main_path], manifest, hashes, emit, force_shutdown=force_shutdown)
    return tr("下载完成，安装包和 download-report.json 已保存。")


class SessionLog:
    """Append-only local log. Failure to write never interrupts installation."""
    def __init__(self, folder=None):
        self.path = None
        self.error = ""
        try:
            folder = Path(folder) if folder is not None else Path(os.environ["LOCALAPPDATA"]) / "StoreAppHelper" / "Logs"
            folder.mkdir(parents=True, exist_ok=True)
            self.path = folder / (time.strftime("%Y%m%d-%H%M%S") + "-" + uuid.uuid4().hex[:8] + ".log")
            with self.path.open("x", encoding="utf-8-sig") as stream:
                stream.write(f"StoreAppHelper {APP_VERSION}\n")
        except (OSError, KeyError) as exc:
            self.path = None
            self.error = str(exc)

    def append(self, line):
        if self.path is None:
            return False
        try:
            with self.path.open("a", encoding="utf-8") as stream:
                stream.write(line + "\n")
            return True
        except OSError as exc:
            self.error = str(exc)
            return False


