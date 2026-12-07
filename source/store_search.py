"""Read-only name search against the Microsoft Store's public web catalog.

This endpoint is used by the Store web experience, not a documented stable SDK.
Only validated catalog identities are returned; no third-party links are opened.
"""
from dataclasses import dataclass
import json
import re
import urllib.error
import urllib.parse
import urllib.request

import core
from i18n import tr


CATALOG_HOST = "storeedgefd.dsx.mp.microsoft.com"
SEARCH_ENDPOINT = "https://" + CATALOG_HOST + "/v9.0/pages/searchResults"
MAX_RESPONSE = 2 * 1024 * 1024
TIMEOUT = 20
PRODUCT_ID = re.compile(r"(?:[A-Z0-9]{12}|XP[A-Z0-9]{12})\Z")


def normalize_query(query):
    if not isinstance(query, str):
        raise core.AppError(tr("请输入应用名称。"))
    query = " ".join(query.split())
    if not query or len(query) > 120:
        raise core.AppError(tr("请输入 1 至 120 个字符的应用名称。"))
    if any(ord(char) < 32 or ord(char) == 127 for char in query):
        raise core.AppError(tr("应用名称包含无效字符。"))
    return query


def browser_search_url(query):
    return "https://apps.microsoft.com/search?" + urllib.parse.urlencode(
        {"query": normalize_query(query), "hl": "zh-CN", "gl": "CN"})


@dataclass(frozen=True)
class SearchResult:
    product_id: str
    name: str
    publisher: str
    description: str = ""

    def __post_init__(self):
        if not isinstance(self.product_id, str) or not PRODUCT_ID.fullmatch(self.product_id.upper()):
            raise core.AppError(tr("搜索结果中的商店 ID 无效。"))
        if not isinstance(self.name, str) or not self.name.strip():
            raise core.AppError(tr("搜索结果缺少应用名称。"))
        if not isinstance(self.publisher, str) or not isinstance(self.description, str):
            raise core.AppError(tr("搜索结果中的应用信息格式无效。"))
        object.__setattr__(self, "product_id", self.product_id.upper())

    @property
    def url(self):
        return "https://apps.microsoft.com/detail/" + self.product_id

    @property
    def supports_package_download(self):
        # XP Win32 catalog entries have 14-character IDs and are not accepted
        # by the existing APPX/MSIX resolver. A 12-character ID is only a
        # candidate; actual package availability is established by resolution.
        return len(self.product_id) == 12


def _catalog_url(value):
    parsed = urllib.parse.urlsplit(value)
    try:
        port = parsed.port
    except ValueError as exc:
        raise core.AppError(tr("搜索服务返回了无效地址。")) from exc
    if (parsed.scheme != "https" or parsed.hostname != CATALOG_HOST
            or parsed.username or parsed.password or port not in (None, 443)):
        raise core.AppError(tr("已拒绝搜索服务的非预期重定向。"))
    return value


class CatalogRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return super().redirect_request(req, fp, code, msg, headers, _catalog_url(newurl))


def _text(value, maximum):
    if not isinstance(value, str):
        return ""
    value = "".join(char for char in value if ord(char) >= 32 or char in "\n\t")
    return value.strip()[:maximum]


def parse_results(data, limit=30):
    """Parse the observed pages/searchResults response envelope explicitly."""
    if not isinstance(data, list):
        raise core.AppError(tr("微软商店搜索响应格式已变化，请使用“网页搜索”打开官方商店。"))
    cards = []
    found_results = False
    for item in data:
        if not isinstance(item, dict):
            continue
        payload = item.get("Payload")
        if not isinstance(payload, dict) or "SearchResults" not in payload:
            continue
        if not isinstance(payload["SearchResults"], list):
            raise core.AppError(tr("微软商店搜索结果格式无效，请稍后重试或使用网页搜索。"))
        found_results = True
        cards.extend(payload["SearchResults"])
    if not found_results:
        raise core.AppError(tr("微软商店没有返回有效的搜索结果列表，请稍后重试或使用网页搜索。"))
    seen, results = set(), []
    for card in cards:
        if not isinstance(card, dict):
            continue
        kind = card.get("TypeTag", "app")
        if not isinstance(kind, str) or kind.lower() not in ("app", "game"):
            continue
        pid = card.get("ProductId")
        name = _text(card.get("Title"), 200)
        if not isinstance(pid, str) or not PRODUCT_ID.fullmatch(pid.upper()) or not name:
            continue
        pid = pid.upper()
        if pid in seen:
            continue
        publisher = _text(card.get("PublisherName"), 200) or tr("未提供发布者")
        description = _text(card.get("LongDescription"), 2000) or _text(card.get("Description"), 2000)
        results.append(SearchResult(pid, name, publisher, description))
        seen.add(pid)
        if len(results) >= limit:
            break
    # A real empty search is different from a malformed non-empty response.
    if cards and not results:
        raise core.AppError(tr("搜索响应中没有可识别的应用条目，请使用网页搜索核对结果。"))
    return results


def search_apps(query, cancel=None, limit=30):
    query = normalize_query(query)
    if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 50:
        raise core.AppError(tr("搜索结果数量必须为 1 至 50。"))

    def check_cancel():
        if cancel is not None:
            core.check_cancel(cancel)

    check_cancel()
    url = SEARCH_ENDPOINT + "?" + urllib.parse.urlencode({
        "query": query, "market": "CN", "locale": "zh-CN", "deviceFamily": "Windows.Desktop"})
    request = urllib.request.Request(url, headers={
        "User-Agent": core.AGENT, "Accept": "application/json", "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.5"})
    try:
        opener = urllib.request.build_opener(CatalogRedirect())
        with opener.open(request, timeout=TIMEOUT) as response:
            _catalog_url(response.geturl())
            raw = bytearray()
            while True:
                check_cancel()
                chunk = response.read(min(64 * 1024, MAX_RESPONSE + 1 - len(raw)))
                if not chunk:
                    break
                raw.extend(chunk)
                if len(raw) > MAX_RESPONSE:
                    raise core.AppError(tr("搜索响应超过大小限制，请缩小应用名称范围后重试。"))
        check_cancel()
        data = json.loads(raw.decode("utf-8-sig"))
        return parse_results(data, limit)
    except urllib.error.HTTPError as exc:
        check_cancel()
        raise core.AppError(tr("微软商店搜索暂时不可用（HTTP {code}），请稍后重试或点击“网页搜索”。", code=exc.code)) from exc
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        check_cancel()
        raise core.AppError(tr("无法连接微软商店搜索，请检查网络或点击“网页搜索”。\n") + str(exc)) from exc
    except (UnicodeError, ValueError) as exc:
        raise core.AppError(tr("微软商店搜索返回的内容不是有效数据，请稍后重试或使用网页搜索。")) from exc
