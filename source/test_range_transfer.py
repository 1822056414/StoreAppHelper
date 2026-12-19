"""Regression tests for HTTP response validation and range checkpoints."""

import hashlib
from io import BytesIO
from pathlib import Path
import re
import tempfile
from threading import Barrier, Event, Lock
import unittest
from unittest.mock import patch
from urllib.error import HTTPError

import range_transfer


URL = "https://tlu.dl.delivery.mp.microsoft.com/package.msix?token=first"
FRESH_URL = URL.replace("first", "fresh")
BODY = bytes(range(256)) * (2 * 1024 * 1024 // 256)
DIGEST = hashlib.sha1(BODY).hexdigest()
FIRST_END = 512 * 1024 - 1
PREFIX_SIZE = 12_345


class Response(BytesIO):
    def __init__(self, url, status, headers, data=b""):
        super().__init__(data)
        self.url, self.status, self.headers = url, status, headers

    def geturl(self):
        return self.url

    def getcode(self):
        return self.status


class FakeServer:
    def __init__(self, respond=None, tag='"revision-1"'):
        self.calls = []
        self.lock = Lock()
        self.respond = respond
        self.tag = tag

    def open(self, request, timeout):
        url = request.full_url
        start, end = map(int, re.fullmatch(r"bytes=(\d+)-(\d+)", request.get_header("Range")).groups())
        tag = request.get_header("If-range")
        with self.lock:
            self.calls.append((url, start, end, tag))
        assert request.get_header("Accept-encoding") == "identity"
        data = BODY[start:end + 1]
        headers = {"Content-Range": f"bytes {start}-{end}/{len(BODY)}", "Content-Length": str(len(data))}
        if self.tag:
            headers["ETag"] = self.tag
        if self.respond:
            result = self.respond(url, start, end, headers, data)
            if result is not None:
                return result
        return Response(url, 206, headers, data)


class Cancelled(Exception):
    pass


class RangeTransferTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.cache = self.root / "cache"
        self.dest = self.root / "result.part"
        self.cancel = Event()
        self.starts = []
        self.progress = []

    def check_cancel(self):
        if self.cancel.is_set():
            raise Cancelled

    def run_download(self, server, *, sha1=DIGEST, url=URL):
        return range_transfer.download(
            url, self.dest, sha1=sha1, cache_dir=self.cache, cancel=self.cancel,
            opener=server, validate_url=lambda value: value, user_agent="RangeFixture",
            started=lambda *args: self.starts.append(args),
            progress=lambda *args: self.progress.append(args), check_cancel=self.check_cancel,
        )

    def test_segment_requests_run_in_parallel_and_reassemble_in_order(self):
        barrier = Barrier(4, timeout=2)

        def respond(_url, start, end, _headers, _data):
            if (start, end) != (0, 0):
                barrier.wait()

        server = FakeServer(respond)
        self.assertTrue(self.run_download(server))
        self.assertEqual(self.dest.read_bytes(), BODY)
        self.assertEqual(self.starts, [(4, 0, len(BODY))])
        self.assertEqual(self.progress[-1], (len(BODY), len(BODY)))
        self.assertEqual(server.calls[0][1:], (0, 0, None))
        self.assertTrue(all(tag == '"revision-1"' for _, _, _, tag in server.calls[1:]))

    def test_incomplete_range_retries_from_last_written_byte(self):
        def respond(url, start, end, headers, data):
            if (start, end) == (0, FIRST_END):
                return Response(url, 206, headers, data[:PREFIX_SIZE])

        server = FakeServer(respond)
        with patch.object(self.cancel, "wait", return_value=False):
            self.assertTrue(self.run_download(server))
        self.assertIn((URL, PREFIX_SIZE, FIRST_END, '"revision-1"'), server.calls)
        self.assertEqual(self.dest.read_bytes(), BODY)

    def test_refresh_url_reuses_completed_bytes_only_with_expected_hash(self):
        def respond(url, start, end, headers, data):
            if (start, end) == (0, FIRST_END):
                return Response(url, 206, headers, data[:PREFIX_SIZE])

        with patch.object(range_transfer, "ATTEMPTS", 1), patch.object(self.cancel, "wait", return_value=False):
            with self.assertRaises(range_transfer.RangeTransferError):
                self.run_download(FakeServer(respond))
        self.assertFalse(self.dest.exists())
        self.assertEqual(next(self.cache.glob("*/000.part")).stat().st_size, PREFIX_SIZE)

        # A temporary server fallback must leave existing checkpoints available.
        unsupported = FakeServer(lambda url, *_: Response(url, 200, {}))
        self.assertFalse(self.run_download(unsupported, url=FRESH_URL))
        self.assertEqual(next(self.cache.glob("*/000.part")).stat().st_size, PREFIX_SIZE)

        server = FakeServer(tag='"revision-2"')
        self.assertTrue(self.run_download(server, url=FRESH_URL))
        self.assertIn((FRESH_URL, PREFIX_SIZE, FIRST_END, '"revision-2"'), server.calls)
        self.assertEqual(self.dest.read_bytes(), BODY)

    def test_redirect_url_and_strong_etag_bind_hashless_checkpoints(self):
        def respond(url, start, end, headers, data):
            if (start, end) == (0, FIRST_END):
                return Response(url, 206, headers, data[:PREFIX_SIZE])

        with patch.object(range_transfer, "ATTEMPTS", 1), patch.object(self.cancel, "wait", return_value=False):
            with self.assertRaises(range_transfer.RangeTransferError):
                self.run_download(FakeServer(respond), sha1="")
        self.assertEqual(next(self.cache.glob("*/000.part")).stat().st_size, PREFIX_SIZE)
        refreshed = FakeServer()
        self.assertTrue(self.run_download(refreshed, sha1="", url=FRESH_URL))
        self.assertEqual(self.starts[-1], (4, 0, len(BODY)))
        self.assertIn((FRESH_URL, 0, FIRST_END, '"revision-1"'), refreshed.calls)
        self.assertEqual(self.dest.read_bytes(), BODY)

    def test_expired_link_surfaces_http_error_and_does_not_write_destination(self):
        def respond(url, start, end, _headers, _data):
            if (start, end) != (0, 0):
                raise HTTPError(url, 403, "Expired", {}, None)

        with self.assertRaises(HTTPError) as error:
            self.run_download(FakeServer(respond))
        self.assertEqual(error.exception.code, 403)
        self.assertFalse(self.dest.exists())

    def test_bad_range_and_missing_validator_trigger_full_download_fallback(self):
        def respond(url, start, end, headers, data):
            if (start, end) == (0, FIRST_END):
                headers["Content-Range"] = f"bytes 1-{end}/{len(BODY)}"
                return Response(url, 206, headers, data)

        self.assertFalse(self.run_download(FakeServer(respond)))
        self.assertFalse(any(self.cache.glob("*/000.part")))
        self.assertFalse(self.run_download(FakeServer(tag='W/"revision-1"'), sha1=""))
        self.assertFalse(self.dest.exists())

    def test_cancelled_range_keeps_prefix_and_discard_leaves_other_files(self):
        class CancelAfterRead(Response):
            def read1(inner_self, size):
                content = super().read1(size)
                self.cancel.set()
                return content

        def respond(url, start, end, headers, data):
            if (start, end) == (0, FIRST_END):
                return CancelAfterRead(url, 206, headers, data[:PREFIX_SIZE])

        with self.assertRaises(Cancelled):
            self.run_download(FakeServer(respond))
        self.assertFalse(self.dest.exists())
        self.assertEqual(next(self.cache.glob("*/000.part")).stat().st_size, PREFIX_SIZE)
        unrelated = self.cache / "verified.json"
        unrelated.write_text("receipt", encoding="utf-8")
        range_transfer.discard(self.cache)
        self.assertFalse(any(self.cache.glob("*/*.part")))
        self.assertEqual(unrelated.read_text(encoding="utf-8"), "receipt")


if __name__ == "__main__":
    unittest.main()
