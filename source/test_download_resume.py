"""Offline workflow tests for resuming downloads and renewing Store links."""

from dataclasses import replace
import hashlib
import io
import json
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import Mock, patch

import core
from test_core import HOST, appx, pkg


class FullResponse(io.BytesIO):
    def __init__(self, url, content):
        super().__init__(content)
        self.url = url
        self.headers = {"Content-Length": str(len(content))}

    def geturl(self):
        return self.url

    def getcode(self):
        return 200


class FullResponseOpener:
    """In-memory Microsoft server that ignores a Range request."""

    def __init__(self, files, before_open=None):
        self.files = files
        self.before_open = before_open
        self.full_gets = []

    def open(self, request, timeout):
        url = request.full_url
        if self.before_open is not None:
            self.before_open(url)
        if not request.has_header("Range"):
            self.full_gets.append(url)
        return FullResponse(url, self.files[url])


class DownloadResumeTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.target = Path(temporary.name)
        self.folders = []
        self.main_bytes = appx(deps=(
            '<PackageDependency Name="Example.Framework" Publisher="CN=Test" MinVersion="1.0.0.0"/>'
        ))
        self.dependency_bytes = appx(name="Example.Framework", framework=True)
        self.main = replace(pkg(sha1=hashlib.sha1(self.main_bytes).hexdigest()), url=HOST + "?main-original")
        self.dependency = replace(pkg("Example.Framework", sha1=hashlib.sha1(self.dependency_bytes).hexdigest()),
                                  url=HOST + "?dependency-original")
        self.packages = [self.main, self.dependency]
        self.contents = {self.main.filename: self.main_bytes, self.dependency.filename: self.dependency_bytes}
        self.network_files = {self.main.url: self.main_bytes, self.dependency.url: self.dependency_bytes}
        dns = patch.object(core.cdn_addresses, "address_openers", return_value=[])
        dns.start()
        self.addCleanup(dns.stop)
        install = patch.object(core, "install_packages", side_effect=AssertionError("Unexpected deployment"))
        install.start()
        self.addCleanup(install.stop)

    def emit(self, kind, data):
        if kind == "folder":
            self.folders.append(Path(data))

    def run_workflow(self, *, cancel=None, refresh=None):
        return core.offline_workflow(self.main, self.packages, self.target, "x64", False,
                                     cancel or threading.Event(), self.emit, refresh=refresh)

    def write_package(self, package, folder, *args, **kwargs):
        path = Path(folder) / package.filename
        content = self.contents[package.filename]
        path.write_bytes(content)
        return path, hashlib.sha256(content).hexdigest()

    def test_refresh_retries_selected_dependency_with_same_identity_and_digest(self):
        fresh_dependency = replace(self.dependency, url=HOST + "?dependency-renewed")
        newer_dependency = replace(pkg("Example.Framework", version="2.0.0.0"), url=HOST + "?different-version")
        refresh = Mock(return_value=[self.main, newer_dependency, fresh_dependency])

        def download(package, folder, *args, **kwargs):
            if package == self.dependency:
                raise core.ExpiredLink(403)
            return self.write_package(package, folder)

        with patch.object(core, "download", side_effect=download) as transfer:
            self.run_workflow(refresh=refresh)

        self.assertEqual([call.args[0] for call in transfer.call_args_list],
                         [self.main, self.dependency, fresh_dependency])
        refresh.assert_called_once()
        report = json.loads((self.folders[-1] / "download-report.json").read_text(encoding="utf-8"))
        self.assertEqual({entry["file"] for entry in report["packages"]},
                         {self.main.filename, self.dependency.filename})

    def test_refresh_rejects_changed_checksum_or_version(self):
        changed_digest = replace(self.main, sha1="0" * 40, url=HOST + "?repackaged")
        changed_version = pkg(version="2.0.0.0", sha1=self.main.sha1)
        refresh = Mock(return_value=[changed_digest, changed_version, self.dependency])
        with patch.object(core, "download", side_effect=core.ExpiredLink(410)) as transfer:
            with self.assertRaises(core.AppError):
                self.run_workflow(refresh=refresh)
        self.assertEqual([call.args[0] for call in transfer.call_args_list], [self.main])
        refresh.assert_called_once()

    def test_repeated_expiry_uses_at_most_one_refresh(self):
        fresh = replace(self.main, url=HOST + "?renewed-but-expired")
        refresh = Mock(return_value=[fresh, self.dependency])
        with patch.object(core, "download", side_effect=core.ExpiredLink(404)) as transfer:
            with self.assertRaises(core.AppError):
                self.run_workflow(refresh=refresh)
        self.assertEqual([call.args[0] for call in transfer.call_args_list], [self.main, fresh])
        refresh.assert_called_once()

    def test_refresh_can_replace_expired_url_when_both_digests_are_missing(self):
        self.main = replace(self.main, sha1="")
        self.packages[0] = self.main
        renewed = replace(self.main, url=HOST + "?digestless-renewed")
        refresh = Mock(return_value=[renewed, self.dependency])

        def download(package, folder, *args, **kwargs):
            if package == self.main:
                raise core.ExpiredLink(403)
            return self.write_package(package, folder)

        with patch.object(core, "download", side_effect=download) as transfer:
            self.run_workflow(refresh=refresh)
        self.assertEqual([call.args[0] for call in transfer.call_args_list],
                         [self.main, renewed, self.dependency])
        refresh.assert_called_once()

    def interrupt_dependency(self):
        cancel = threading.Event()

        def before_open(url):
            if url == self.dependency.url:
                cancel.set()
                core.check_cancel(cancel)

        opener = FullResponseOpener(self.network_files, before_open)
        with patch.object(core.urllib.request, "build_opener", return_value=opener):
            with self.assertRaises(core.Cancelled):
                self.run_workflow(cancel=cancel)
        self.assertEqual(opener.full_gets, [self.main.url])
        return self.folders[-1]

    def test_retry_reuses_verified_main_after_dependency_interrupt(self):
        interrupted = self.interrupt_dependency()
        self.assertEqual((interrupted / self.main.filename).read_bytes(), self.main_bytes)
        opener = FullResponseOpener(self.network_files)
        with patch.object(core.urllib.request, "build_opener", return_value=opener):
            self.run_workflow()
        self.assertEqual(self.folders[-1], interrupted)
        self.assertEqual(opener.full_gets, [self.dependency.url])
        self.assertEqual((interrupted / self.dependency.filename).read_bytes(), self.dependency_bytes)
        self.assertTrue((interrupted / "download-report.json").is_file())

    def test_retry_redownloads_a_finished_file_with_invalid_checksum(self):
        interrupted = self.interrupt_dependency()
        # The replacement is still a ZIP with a valid manifest. An archive check alone cannot validate it.
        (interrupted / self.main.filename).write_bytes(appx(publisher="CN=Different"))
        opener = FullResponseOpener(self.network_files)
        with patch.object(core.urllib.request, "build_opener", return_value=opener):
            self.run_workflow()
        self.assertEqual(opener.full_gets, [self.main.url, self.dependency.url])
        self.assertEqual((self.folders[-1] / self.main.filename).read_bytes(), self.main_bytes)

    def test_retry_redownloads_a_finished_file_without_expected_checksum(self):
        self.main = replace(self.main, sha1="")
        self.packages[0] = self.main
        self.interrupt_dependency()
        opener = FullResponseOpener(self.network_files)
        with patch.object(core.urllib.request, "build_opener", return_value=opener):
            self.run_workflow()
        self.assertEqual(opener.full_gets, [self.main.url, self.dependency.url])


if __name__ == "__main__":
    unittest.main(verbosity=2)
