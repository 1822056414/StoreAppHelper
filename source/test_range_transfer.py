"""Regression tests for HTTP response validation and range checkpoints."""

import hashlib
from io import BytesIO
from pathlib import Path
import re
import tempfile
from threading import Barrier, Event, Lock
import unittest
from unittest.mock import patch
from urllib.error import HTTPError, URLError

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
    def __init__(self, respond=None, tag='"revision-1"', body=BODY):
        self.calls = []
        self.lock = Lock()
        self.respond = respond
        self.tag = tag
        self.body = body

    def open(self, request, timeout):
        url = request.full_url
        start, end = map(int, re.fullmatch(r"bytes=(\d+)-(\d+)", request.get_header("Range")).groups())
        tag = request.get_header("If-range")
        with self.lock:
            self.calls.append((url, start, end, tag))
        assert request.get_header("Accept-encoding") == "identity"
        data = self.body[start:end + 1]
        headers = {"Content-Range": f"bytes {start}-{end}/{len(self.body)}", "Content-Length": str(len(data))}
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
        self.sources = []

    def check_cancel(self):
        if self.cancel.is_set():
            raise Cancelled

    def run_download(self, server, *, sha1=DIGEST, url=URL, **kwargs):
        return range_transfer.download(
            url, self.dest, sha1=sha1, cache_dir=self.cache, cancel=self.cancel,
            opener=server, validate_url=lambda value: value, user_agent="RangeFixture",
            started=lambda *args: self.starts.append(args),
            progress=lambda *args: self.progress.append(args), check_cancel=self.check_cancel,
            sources_started=self.sources.append, **kwargs,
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

    def test_workers_share_a_slow_tail_and_resume_repartitioned_bytes(self):
        body = BODY * 4
        digest = hashlib.sha1(body).hexdigest()
        end_of_first_part = len(BODY) - 1
        tail_opened = Event()
        cancel = self.cancel

        class SlowFirstResponse(Response):
            def read1(self, size):
                if not tail_opened.wait(2):
                    raise TimeoutError("A freed worker did not pick up the tail.")
                data = super().read1(size)
                cancel.set()
                return data

        def respond(url, start, end, headers, data):
            if (start, end) == (0, end_of_first_part):
                return SlowFirstResponse(url, 206, headers, data)
            if 0 < start <= end_of_first_part:
                tail_opened.set()

        with self.assertRaises(Cancelled):
            self.run_download(FakeServer(respond, body=body), sha1=digest, max_connections=4)
        self.assertTrue(tail_opened.is_set())
        self.assertTrue(any(self.cache.glob("*/*-*.part")))
        saved = sum(piece.stat().st_size for piece in self.cache.glob("*/*.part"))
        self.assertGreater(saved, 0)
        self.assertFalse(self.dest.exists())
        self.cancel.clear()
        self.assertTrue(self.run_download(FakeServer(body=body), sha1=digest, max_connections=8))
        self.assertEqual(self.starts[-1][1], saved)
        self.assertEqual(self.dest.read_bytes(), body)

    def test_configured_parallel_workers_can_use_distinct_pins_and_validators(self):
        body = BODY * 4
        digest = hashlib.sha1(body).hexdigest()
        first_wave = Event()
        barrier = Barrier(8, action=first_wave.set, timeout=2)

        def respond(_url, start, end, _headers, _data):
            if (start, end) != (0, 0) and not first_wave.is_set():
                barrier.wait()

        first = FakeServer(respond, tag='"route-a"', body=body)
        second = FakeServer(respond, tag='"route-b"', body=body)
        self.assertTrue(self.run_download(first, sha1=digest, max_connections=8, alternates=[(URL, second)]))
        self.assertEqual(self.starts, [(8, 0, len(body))])
        self.assertEqual(self.sources, [2])
        self.assertGreater(len(first.calls), 1)
        self.assertGreater(len(second.calls), 1)
        self.assertTrue(all(call[-1] == '"route-a"' for call in first.calls[1:]))
        self.assertTrue(all(call[-1] == '"route-b"' for call in second.calls[1:]))
        self.assertEqual(self.dest.read_bytes(), body)

    def test_failed_alternate_retries_on_verified_primary_with_same_checkpoint(self):
        def fail(url, start, end, _headers, _data):
            if (start, end) != (0, 0):
                raise URLError("fixture interrupted")

        first, second = FakeServer(), FakeServer(fail)
        self.assertTrue(self.run_download(first, alternates=[(URL, second)]))
        self.assertGreater(len(second.calls), 1)
        self.assertEqual(self.dest.read_bytes(), BODY)

    def test_throttled_source_with_long_cooldown_is_not_retried_in_this_run(self):
        def throttle(url, start, end, _headers, _data):
            if (start, end) != (0, 0):
                raise HTTPError(url, 429, "Too many requests", {"Retry-After": "120"}, None)

        first, second = FakeServer(), FakeServer(throttle)
        self.assertTrue(self.run_download(first, alternates=[(URL, second)]))
        blocked = second.calls[1:]
        self.assertGreaterEqual(len(blocked), 1)
        self.assertLessEqual(len(blocked), 2)  # Both initially assigned workers may already be in flight.
        self.assertEqual(len({call[1:3] for call in blocked}), len(blocked))
        self.assertEqual(self.dest.read_bytes(), BODY)

    def test_alternate_candidates_need_digest_and_same_total(self):
        wrong_total = FakeServer(body=BODY + b"!")
        self.assertTrue(self.run_download(FakeServer(), alternates=[(FRESH_URL, wrong_total)]))
        self.assertEqual(wrong_total.calls, [(FRESH_URL, 0, 0, None)])
        self.assertEqual(self.sources[-1], 1)
        self.dest.unlink()
        unchecked = FakeServer()
        self.assertTrue(self.run_download(FakeServer(), sha1="", alternates=[(FRESH_URL, unchecked)]))
        self.assertEqual(unchecked.calls, [])


if __name__ == "__main__":
    unittest.main()
