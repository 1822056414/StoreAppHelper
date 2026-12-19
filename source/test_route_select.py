"""Exercise conservative route selection without using the network."""

from io import BytesIO
from threading import Barrier, Event
import time
import unittest
from unittest.mock import patch
from urllib.parse import urlsplit

from route_select import Route, SAMPLE_BYTES, order_routes


PREFERRED = "https://tlu.dl.delivery.mp.microsoft.com/sample.msix?test_key=hidden"
SAMPLE = b"a" * SAMPLE_BYTES
TOTAL = 3 * SAMPLE_BYTES


class _Response(BytesIO):
    def __init__(self, url, body, total, status=206):
        super().__init__(body)
        self.url, self.status = url, status
        self.headers = {
            "Content-Range": f"bytes 0-{SAMPLE_BYTES - 1}/{total}",
            "Content-Length": str(SAMPLE_BYTES),
        }

    def geturl(self):
        return self.url

    def getcode(self):
        return self.status


class _Opener:
    def __init__(self, *, seconds=0, barrier=None, reason=None, final_url=None, total=TOTAL, body=SAMPLE):
        self.calls = []
        self.seconds, self.barrier, self.reason = seconds, barrier, reason
        self.final_url, self.total, self.body = final_url, total, body

    def open(self, request, timeout):
        self.calls.append((request.full_url, request.get_header("Range"), request.get_header("Accept-encoding")))
        if self.barrier:
            self.barrier.wait()
        time.sleep(self.seconds)
        return _Response(self.final_url or request.full_url, self.body, self.total, self.reason or 206)


class _Cancelled(Exception):
    pass


class RouteSelectionTests(unittest.TestCase):
    def setUp(self):
        self.cancel = Event()
        self.reported = []
        self.compatible = []

    def check_cancel(self):
        if self.cancel.is_set():
            raise _Cancelled

    @staticmethod
    def validate_url(url):
        address = urlsplit(url)
        if address.hostname != "tlu.dl.delivery.mp.microsoft.com":
            raise ValueError("Reject the non-Microsoft fixture address.")
        return address._replace(fragment="").geturl()

    def select(self, routes):
        return order_routes(routes, validate_url=self.validate_url, user_agent="FixtureAgent",
                            cancel=self.cancel, check_cancel=self.check_cancel, report=self.reported.append,
                            compatible=self.compatible.append)

    def test_single_normalized_route_does_not_make_an_extra_request(self):
        opener = _Opener()
        results = self.select([
            Route("https://invalid.example/file", opener),
            Route(PREFERRED, opener), Route(PREFERRED + "#fragment", opener),
        ])
        self.assertEqual(results, [Route(PREFERRED, opener)])
        self.assertEqual(opener.calls, [])

    def test_matching_bytes_and_material_advantage_can_select_another_address(self):
        barrier = Barrier(2, timeout=1)
        initial = Route(PREFERRED, _Opener(seconds=.26, barrier=barrier))
        other = Route(PREFERRED, _Opener(barrier=barrier), "192.0.2.20")
        self.assertEqual(self.select([initial, other]), [other, initial])
        self.assertEqual(self.compatible, [other, initial])
        self.assertEqual(other.opener.calls, [(PREFERRED, "bytes=0-65535", "identity")])
        self.assertEqual(self.reported[1].address, "192.0.2.20")
        self.assertEqual(self.reported[1].route, "https://tlu.dl.delivery.mp.microsoft.com")

    def test_fast_near_tie_keeps_the_original_route(self):
        initial = Route(PREFERRED, _Opener(seconds=.025))
        other = Route(PREFERRED, _Opener(), "192.0.2.21")
        self.assertEqual(self.select([initial, other]), [initial, other])

    def test_conflicting_size_or_prefix_excludes_alternate_route(self):
        initial = Route(PREFERRED, _Opener())
        wrong_size = Route(PREFERRED, _Opener(total=TOTAL * 2), "192.0.2.22")
        wrong_prefix = Route(PREFERRED, _Opener(body=b"b" * SAMPLE_BYTES), "192.0.2.23")
        self.assertEqual(self.select([initial, wrong_size, wrong_prefix]), [initial])
        self.assertEqual(len(self.reported), 1)
        self.assertEqual(self.compatible, [initial])

    def test_full_response_short_body_and_invalid_redirect_are_unproven(self):
        full = Route(PREFERRED, _Opener(reason=200))
        short = Route(PREFERRED, _Opener(body=SAMPLE[:-1]), "192.0.2.24")
        redirected = Route(PREFERRED, _Opener(final_url="https://invalid.example/file"), "192.0.2.25")
        validated_order = [full, short, redirected]
        self.assertEqual(self.select(validated_order), validated_order)
        self.assertEqual(self.reported, [])
        self.assertEqual(self.compatible, [])

    def test_valid_sample_can_lead_when_preferred_route_cannot_be_measured(self):
        initial = Route(PREFERRED, _Opener(reason=200))
        good = Route(PREFERRED, _Opener(), "192.0.2.26")
        self.assertEqual(self.select([initial, good]), [good, initial])

    def test_slow_probe_does_not_block_download_selection_past_deadline(self):
        initial = Route(PREFERRED, _Opener(seconds=.5))
        other = Route(PREFERRED, _Opener(), "192.0.2.27")
        started = time.monotonic()
        with patch("route_select.PROBE_WINDOW", .10):
            self.assertEqual(self.select([initial, other]), [other, initial])
        self.assertLess(time.monotonic() - started, .40)

    def test_cancel_is_not_silently_interpreted_as_failed_probes(self):
        class CancelOnOpen(_Opener):
            def open(inner, *args, **kwargs):
                self.cancel.set()
                return super().open(*args, **kwargs)

        with self.assertRaises(_Cancelled):
            self.select([Route(PREFERRED, CancelOnOpen()), Route(PREFERRED, _Opener(), "192.0.2.28")])


if __name__ == "__main__":
    unittest.main()
