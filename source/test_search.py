import io
import json
import threading
import unittest
from unittest.mock import patch
import urllib.error
import urllib.parse
import urllib.request

import core
import store_search as search


def card(pid="9PLM9XGG6VKS", title="ChatGPT", publisher="OpenAI", **extra):
    return {"ProductId": pid, "Title": title, "PublisherName": publisher, "TypeTag": "app", **extra}


def envelope(cards):
    return [{"Payload": {"Title": "页面"}}, {"Payload": {"SearchResults": cards}}]


class Response(io.BytesIO):
    def __init__(self, data, url=search.SEARCH_ENDPOINT):
        super().__init__(data)
        self.url = url

    def geturl(self):
        return self.url


class Opener:
    def __init__(self, data, url=search.SEARCH_ENDPOINT):
        self.data, self.url = data, url
        self.requests = []

    def open(self, request, timeout):
        self.requests.append((request, timeout))
        return Response(self.data, self.url)


class SearchTests(unittest.TestCase):
    def test_parses_names_publishers_and_canonical_links(self):
        results = search.parse_results(envelope([card(LongDescription="说明"), card("9N8CJ4W95TBZ", "ChatGPT (Beta)")]))
        self.assertEqual([x.name for x in results], ["ChatGPT", "ChatGPT (Beta)"])
        self.assertEqual(results[0].publisher, "OpenAI")
        self.assertEqual(results[0].description, "说明")
        self.assertEqual(results[0].url, "https://apps.microsoft.com/detail/9PLM9XGG6VKS")
        self.assertTrue(results[0].supports_package_download)

    def test_win32_results_are_visible_but_not_package_candidates(self):
        item = search.parse_results(envelope([card("XPFCKBRNFZQ62G", "微信", "Tencent WeChat Limited")]))[0]
        self.assertEqual(item.name, "微信")
        self.assertFalse(item.supports_package_download)
        self.assertEqual(item.url, "https://apps.microsoft.com/detail/XPFCKBRNFZQ62G")

    def test_rejects_injected_ids_deduplicates_and_limits(self):
        cards = [card("https://evil.test"), card("9PLM9XGG6VKS/"), card(), card("9plm9xgg6vks", "duplicate"), card("9N8CJ4W95TBZ", "Beta")]
        results = search.parse_results(envelope(cards))
        self.assertEqual(len(results), 2)
        self.assertEqual(len(search.parse_results(envelope(cards), limit=1)), 1)
        with self.assertRaises(core.AppError):
            search.SearchResult("javascript:run", "fake", "fake")

    def test_empty_search_and_invalid_response_are_distinct(self):
        self.assertEqual(search.parse_results(envelope([])), [])
        for data in ({}, [], [{"Payload": {}}], [{"Payload": {"SearchResults": "bad"}}], envelope([card("invalid")])):
            with self.assertRaises(core.AppError):
                search.parse_results(data)

    def test_chinese_query_is_encoded_and_no_shell_or_installer_used(self):
        opener = Opener(json.dumps(envelope([card("XPFCKBRNFZQ62G", "微信", "Tencent")]), ensure_ascii=False).encode())
        with patch.object(search.urllib.request, "build_opener", return_value=opener):
            items = search.search_apps("  微信  ")
        self.assertEqual(items[0].name, "微信")
        request, timeout = opener.requests[0]
        query = urllib.parse.parse_qs(urllib.parse.urlsplit(request.full_url).query)
        self.assertEqual(query["query"], ["微信"])
        self.assertEqual(query["locale"], ["zh-CN"])
        self.assertEqual(timeout, 20)
        self.assertIsNone(request.data)

    def test_browser_url_escapes_query_characters(self):
        url = search.browser_search_url("测试 & ChatGPT")
        self.assertTrue(url.startswith("https://apps.microsoft.com/search?"))
        self.assertEqual(urllib.parse.parse_qs(urllib.parse.urlsplit(url).query)["query"], ["测试 & ChatGPT"])

    def test_query_and_limit_validation(self):
        for value in ("", "   ", "a" * 121, None, "x\x00x"):
            with self.assertRaises(core.AppError):
                search.search_apps(value)
        for value in (0, 51, True, "30"):
            with self.assertRaises(core.AppError):
                search.search_apps("ChatGPT", limit=value)

    def test_redirect_and_response_hosts_are_restricted(self):
        handler = search.CatalogRedirect()
        request = urllib.request.Request(search.SEARCH_ENDPOINT)
        for url in ("http://" + search.CATALOG_HOST + "/x", "https://evil.test/x", "https://" + search.CATALOG_HOST + ".evil.test/x", "https://user@" + search.CATALOG_HOST + "/x", "https://" + search.CATALOG_HOST + ":444/x"):
            with self.assertRaises(core.AppError):
                handler.redirect_request(request, None, 302, "", {}, url)
        response = handler.redirect_request(request, None, 302, "", {}, search.SEARCH_ENDPOINT + "?next=1")
        self.assertTrue(response.full_url.endswith("?next=1"))
        with patch.object(search.urllib.request, "build_opener", return_value=Opener(b"[]", "https://evil.test")):
            with self.assertRaises(core.AppError):
                search.search_apps("test")

    def test_oversized_response_and_invalid_json(self):
        for content in (b"x" * (search.MAX_RESPONSE + 1), b"<html>denied</html>"):
            with patch.object(search.urllib.request, "build_opener", return_value=Opener(content)):
                with self.assertRaises(core.AppError):
                    search.search_apps("test")

    def test_cancellation_before_and_during_read(self):
        event = threading.Event()
        event.set()
        with patch.object(search.urllib.request, "build_opener") as build:
            with self.assertRaises(core.Cancelled):
                search.search_apps("test", event)
            build.assert_not_called()
        event.clear()
        class Cancelling(Opener):
            def open(self, request, timeout):
                event.set()
                return super().open(request, timeout)
        with patch.object(search.urllib.request, "build_opener", return_value=Cancelling(b"[]")):
            with self.assertRaises(core.Cancelled):
                search.search_apps("test", event)

    def test_network_errors_are_not_empty_search_results(self):
        for exc in (urllib.error.HTTPError(search.SEARCH_ENDPOINT, 429, "limited", {}, None), urllib.error.URLError("failed"), TimeoutError("timeout")):
            with patch.object(search.urllib.request, "build_opener") as build:
                build.return_value.open.side_effect = exc
                with self.assertRaises(core.AppError):
                    search.search_apps("test")


if __name__ == "__main__":
    unittest.main(verbosity=2)
