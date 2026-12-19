import hashlib
import json
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import patch

import core
import remote_ops
from test_core import appx, pkg, HOST
from test_local import installed


class RemoteTests(unittest.TestCase):
    def test_http_payload_requires_hash_and_never_downgrades_https(self):
        from test_core import Opener
        from dataclasses import replace
        import urllib.request
        content = appx()
        package = replace(pkg(), url=HOST.replace("https:", "http:"))
        with tempfile.TemporaryDirectory() as folder:
            with self.assertRaisesRegex(core.AppError, "SHA-1"):
                core.download(package, folder, threading.Event(), lambda *a: None, Opener(content))
            package = replace(package, sha1=hashlib.sha1(content).hexdigest())
            path, _ = core.download(package, folder, threading.Event(), lambda *a: None, Opener(content))
            self.assertEqual(path.read_bytes(), content)
        self.assertTrue(core.download_url(package.url, allow_http=True).startswith("http:"))
        handler = core.SafeRedirect(allow_http=True)
        with self.assertRaises(core.AppError):
            handler.redirect_request(urllib.request.Request(HOST), None, 302, "", {}, package.url)

    def test_validate_all_links_before_download(self):
        with tempfile.TemporaryDirectory() as folder, patch.object(core, "download") as download:
            with self.assertRaises(core.AppError):
                remote_ops.direct_downloads(HOST + "\nhttps://evil.test/unsafe.msix", folder, threading.Event(), lambda *a: None)
            download.assert_not_called()
            self.assertEqual(list(Path(folder).iterdir()), [])

    def test_direct_links_identify_main_dependencies_and_report(self):
        data = [appx(), appx(name="Example.Framework", framework=True)]
        def download(package, folder, cancel, emit, *, cache_root=None):
            path = Path(folder) / package.filename
            content = data.pop(0)
            path.write_bytes(content)
            return path, hashlib.sha256(content).hexdigest()
        with tempfile.TemporaryDirectory() as folder, patch.object(core, "download", side_effect=download):
            main = remote_ops.direct_downloads(HOST + "?main\n" + HOST + "?dep", folder, threading.Event(), lambda *a: None)
            self.assertTrue(main.name.startswith("Example.App_1.2.0.0"))
            report = json.loads((main.parent / "download-report.json").read_text(encoding="utf-8"))
            self.assertEqual(len(report["packages"]), 2)

    def test_online_install_download_can_reuse_installed_dependency(self):
        main = pkg()
        def download(package, folder, cancel, emit, *, cache_root=None):
            path = Path(folder) / package.filename
            content = appx(deps='<PackageDependency Name="Example.Framework" Publisher="CN=Test" MinVersion="1.0.0.0"/>')
            path.write_bytes(content)
            return path, hashlib.sha256(content).hexdigest()
        with tempfile.TemporaryDirectory() as folder, patch.object(core, "download", side_effect=download), patch.object(core, "install_packages") as deploy:
            result = core.offline_workflow(main, [main], folder, "x64", False, threading.Event(), lambda *a: None,
                                           installed=[installed("Example.Framework", framework=True)])
            self.assertIn("下载完成", result)
            deploy.assert_not_called()


if __name__ == "__main__":
    unittest.main(verbosity=2)
