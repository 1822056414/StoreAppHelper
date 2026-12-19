from dataclasses import replace
import hashlib
import json
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import patch

import core
from route_select import Route
from test_core import HOST, appx, pkg


ALTERNATE = "https://download.windowsupdate.com/c/msdownload/example"


class RouteIntegrationTests(unittest.TestCase):
    def test_only_same_filename_and_checksum_create_alternatives(self):
        package = pkg()

        def row(url, digest):
            return f'<tr><td><a href="{url}">{package.filename}</a></td><td>{digest}</td><td>1 MB</td></tr>'

        candidates = core.parse_packages("".join((
            row(HOST, "1" * 40),
            row(ALTERNATE, "1" * 40),
            row(ALTERNATE, "1" * 40),
            row(HOST + "?changed", "2" * 40),
            row(HOST + "?unknown", ""),
            row("https://unrelated.example/pkg", "1" * 40),
        )))
        self.assertEqual(len(candidates), 1)
        actual = candidates[0]
        self.assertEqual((actual.url, actual.alternate_urls), (HOST, (ALTERNATE,)))

    def test_https_does_not_add_http_or_unconfirmed_package_aliases(self):
        primary = object()
        http_link = HOST.replace("https:", "http:") + "?alternate"
        verified = replace(pkg(sha1="a" * 40), alternate_urls=(http_link,))
        unknown = replace(pkg(), alternate_urls=(ALTERNATE,))
        with patch.object(core.cdn_addresses, "address_openers", return_value=[]):
            for package in (verified, unknown):
                self.assertEqual(core._route_candidates(package, HOST, primary, lambda: None, package.sha1),
                                 [Route(HOST, primary)])

    def test_workflow_falls_back_with_same_checkpoint_and_reports_fallback_host(self):
        content = appx()
        package = replace(pkg(sha1=hashlib.sha1(content).hexdigest()), alternate_urls=(ALTERNATE,))
        routes = [Route(HOST, object()), Route(ALTERNATE, object())]
        attempts = []

        def fetch(package, url, dest, cache_dir, cancel, emit, opener, sha1, **options):
            attempts.append((url, cache_dir, sha1))
            if url == HOST:
                raise core.DownloadInterrupted("temporary")
            dest.write_bytes(content)
            return dest, hashlib.sha256(content).hexdigest()

        with (tempfile.TemporaryDirectory() as target,
              patch.object(core, "_route_candidates", return_value=routes),
              patch.object(core.route_select, "order_routes", return_value=routes) as compare,
              patch.object(core, "_download_ranges", side_effect=fetch)):
            core.offline_workflow(package, [package], target, "x64", False, threading.Event(), lambda *_: None)
            report = json.loads(next(Path(target).rglob("download-report.json")).read_text(encoding="utf-8"))
            self.assertEqual(report["packages"][0]["source_host"], "download.windowsupdate.com")
            compare.assert_called_once()
        self.assertEqual([attempt[0] for attempt in attempts], [HOST, ALTERNATE])
        self.assertEqual(attempts[0][1:], attempts[1][1:])

    def test_integrity_failure_does_not_attempt_other_routes(self):
        routes = [Route(HOST, object()), Route(ALTERNATE, object())]
        with (tempfile.TemporaryDirectory() as target,
              patch.object(core, "_route_candidates", return_value=routes),
              patch.object(core.route_select, "order_routes", return_value=routes),
              patch.object(core, "_download_ranges", side_effect=core.AppError("digest mismatch")) as fetch):
            with self.assertRaisesRegex(core.AppError, "digest mismatch"):
                core.offline_workflow(pkg(), [pkg()], target, "x64", False, threading.Event(), lambda *_: None)
            fetch.assert_called_once()

    def test_auto_passes_only_matching_routes_to_parallel_transfer(self):
        content = appx()
        package = pkg(sha1=hashlib.sha1(content).hexdigest())
        primary = Route(HOST, object())
        compatible = Route(ALTERNATE, object())
        unproven = Route(HOST + "?temporary", object())
        routes = [primary, compatible, unproven]

        def fetch(package, url, dest, cache_dir, cancel, emit, opener, sha1, **options):
            self.assertEqual(options["max_connections"], 16)
            self.assertEqual(options["alternates"], ((compatible.url, compatible.opener),))
            dest.write_bytes(content)
            return dest, hashlib.sha256(content).hexdigest()

        with (tempfile.TemporaryDirectory() as target,
              patch.object(core, "_route_candidates", return_value=routes),
              patch.object(core, "_order_routes", return_value=(routes, [primary, compatible])),
              patch.object(core, "_download_ranges", side_effect=fetch) as transfer):
            core.offline_workflow(package, [package], target, "x64", False, threading.Event(),
                                  lambda *_: None, max_connections=16)
            transfer.assert_called_once()


if __name__ == "__main__":
    unittest.main()
