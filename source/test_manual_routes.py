from dataclasses import replace
import hashlib
from pathlib import Path
import tempfile
from threading import Event
import unittest
from unittest.mock import Mock, patch
from urllib.request import Request

import cdn_addresses
import core
from route_select import Route
from test_core import HOST, appx, pkg


class ManualRouteTests(unittest.TestCase):
    def setUp(self):
        target = tempfile.TemporaryDirectory()
        self.addCleanup(target.cleanup)
        self.target = Path(target.name)
        self.cancel = Event()
        self.main_body = appx(deps='<PackageDependency Name="Example.Framework" MinVersion="1.0.0.0"/>')
        self.dependency_body = appx("Example.Framework", framework=True)
        self.main = replace(pkg(sha1=hashlib.sha1(self.main_body).hexdigest()), url=HOST + "?fixture=private")
        self.dependency = pkg("Example.Framework", sha1=hashlib.sha1(self.dependency_body).hexdigest())
        self.primary = Mock()
        self.pinned = Mock()
        self.address = "192.0.2.9"

    def routes(self, package):
        return [Route(package.url, self.primary), Route(package.url, self.pinned, self.address)]

    def pending_choice(self):
        with patch.object(core, "_route_candidates", return_value=self.routes(self.main)):
            return core.available_routes(self.main, self.cancel)[1].id

    def run_workflow(self, choice, **kwargs):
        return core.offline_workflow(self.main, [self.main, self.dependency], self.target, "x64", False,
                                     self.cancel, lambda *_: None, route_choice=choice, **kwargs)

    def test_descriptors_mask_tokens_and_recommend_only_benchmarked_route(self):
        routes = self.routes(self.main)
        with (patch.object(core, "_route_candidates", return_value=routes),
              patch.object(core, "_order_routes", return_value=(list(reversed(routes)), True)) as measure):
            listed = core.available_routes(self.main, self.cancel)
            measure.assert_not_called()
            tested = core.available_routes(self.main, self.cancel, test=True)
        self.assertFalse(any(item.recommended for item in listed))
        self.assertEqual([item.id for item in tested], [listed[1].id, listed[0].id])
        self.assertTrue(tested[0].recommended)
        self.assertFalse(tested[1].recommended)
        self.assertIn(self.address, tested[0].label)
        self.assertNotIn("private", repr(tested))

    def test_unavailable_pinned_route_is_checked_before_transfer(self):
        choice = self.pending_choice()
        with (patch.object(core, "_route_candidates", return_value=self.routes(self.main)[:1]) as discover,
              patch.object(core, "_download_ranges") as transfer):
            with self.assertRaises(core.ManualRouteUnavailable):
                self.run_workflow(choice)
        self.assertIs(discover.call_args.kwargs["strict"], True)
        transfer.assert_not_called()

    def test_manual_failure_does_not_probe_or_try_other_routes(self):
        choice = self.pending_choice()
        with (patch.object(core, "_route_candidates", return_value=self.routes(self.main)),
              patch.object(core, "_order_routes") as measure,
              patch.object(core, "_download_ranges", side_effect=core.DownloadInterrupted("fixture")) as transfer):
            with self.assertRaises(core.ManualRouteError):
                self.run_workflow(choice)
        transfer.assert_called_once()
        self.assertIs(transfer.call_args.args[-2], self.pinned)
        self.assertEqual(transfer.call_args.kwargs["alternates"], ())
        measure.assert_not_called()

    def test_refreshed_query_keeps_same_pin_checkpoint_and_automatic_dependencies(self):
        choice = self.pending_choice()
        refreshed = replace(self.main, url=HOST + "?fixture=refreshed")
        attempts = []

        def discover(package, *args, **kwargs):
            return self.routes(package) if package.name == self.main.name else [Route(package.url, self.primary)]

        def transfer(package, url, dest, cache, cancel, emit, opener, sha1, **options):
            attempts.append((url, cache, opener))
            if package == self.main:
                raise core.ExpiredLink(403)
            body = self.main_body if package == refreshed else self.dependency_body
            dest.write_bytes(body)
            return dest, hashlib.sha256(body).hexdigest()

        with (patch.object(core, "_route_candidates", side_effect=discover),
              patch.object(core, "_download_ranges", side_effect=transfer)):
            self.run_workflow(choice, refresh=lambda: [refreshed, self.dependency])
        self.assertEqual([entry[0] for entry in attempts], [self.main.url, refreshed.url, self.dependency.url])
        self.assertEqual(attempts[0][1], attempts[1][1])
        self.assertEqual([entry[2] for entry in attempts], [self.pinned, self.pinned, self.primary])

    def test_refreshed_path_does_not_switch_manual_route(self):
        choice = self.pending_choice()
        changed = replace(self.main, url=HOST + "-different-path")

        def discover(package, *args, **kwargs):
            return self.routes(package)

        with (patch.object(core, "_route_candidates", side_effect=discover),
              patch.object(core, "_download_ranges", side_effect=core.ExpiredLink(410)) as transfer):
            with self.assertRaises(core.ManualRouteUnavailable):
                self.run_workflow(choice, refresh=lambda: [changed])
        transfer.assert_called_once()

    def test_ambiguous_signed_routes_avoid_query_stable_selection(self):
        second = self.main.url.replace("private", "second")
        routes = [Route(self.main.url, self.primary), Route(second, self.primary)]
        with patch.object(core, "_route_candidates", return_value=routes):
            listed = core.available_routes(self.main, self.cancel)
        self.assertEqual(len({item.id for item in listed}), 2)
        self.assertEqual(len({item.label for item in listed}), 2)
        with patch.object(core, "_route_candidates", return_value=routes[:1]):
            self.assertNotEqual(core.available_routes(self.main, self.cancel)[0].id, listed[0].id)

    def test_new_proxy_cannot_silently_unpin_manual_line(self):
        origin = cdn_addresses._origin(HOST)
        handler = cdn_addresses._AddressHTTPSHandler(origin, self.address, strict=True)
        request = Request(HOST)
        with (patch.object(cdn_addresses, "_uses_proxy", return_value=True),
              patch("urllib.request.HTTPSHandler.https_open") as standard):
            with self.assertRaises(cdn_addresses.AddressUnavailable):
                handler.https_open(request)
        standard.assert_not_called()


if __name__ == "__main__":
    unittest.main()
