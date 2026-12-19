import base64
from dataclasses import replace
import hashlib
import io
import json
from pathlib import Path
import subprocess
import tempfile
import threading
import unittest
from unittest.mock import patch
import urllib.error
import urllib.request
import zipfile

import core

HOST = "https://tlu.dl.delivery.mp.microsoft.com/filestreamingservice/files/test"


def pkg(name="Example.App", version="1.2.0.0", arch="x64", ext="msix", resource="", sha1=""):
    filename = f"{name}_{version}_{arch}_{resource}_8wekyb3d8bbwe.{ext}"
    return core.Package(filename, HOST, name, version, arch, resource, "8wekyb3d8bbwe", ext, sha1)


def appx(name="Example.App", framework=False, deps="", arch="x64", version="1.2.0.0", publisher="CN=Test"):
    stream = io.BytesIO()
    manifest = f'''<Package xmlns="http://schemas.microsoft.com/appx/manifest/foundation/windows10">
    <Identity Name="{name}" Publisher="{publisher}" Version="{version}" ProcessorArchitecture="{arch}"/>
    <Properties><Framework>{str(framework).lower()}</Framework></Properties>
    <Dependencies>{deps}<TargetDeviceFamily Name="Windows.Desktop" MinVersion="10.0.19041.0"/></Dependencies>
    </Package>'''
    with zipfile.ZipFile(stream, "w") as archive:
        archive.writestr("AppxManifest.xml", manifest)
    return stream.getvalue()


class Response(io.BytesIO):
    def __init__(self, data, **headers):
        super().__init__(data)
        self.headers = {"Content-Length": str(len(data)), **headers}

    def geturl(self):
        return HOST


class Opener:
    def __init__(self, data, **headers):
        self.data, self.headers, self.calls = data, headers, 0

    def open(self, request, timeout=30):
        self.calls += 1
        return Response(self.data, **self.headers)


class CoreTests(unittest.TestCase):
    def test_product_links(self):
        links = ["9nblggh4qghw", "https://apps.microsoft.com/detail/9NBLGGH4QGHW?hl=zh-CN",
                 "https://www.microsoft.com/zh-cn/p/microsoft-sticky-notes/9nblggh4qghw?activetab=pivot:overviewtab",
                 "ms-windows-store://pdp/?ProductId=9NBLGGH4QGHW"]
        for value in links:
            self.assertEqual(core.product_id(value), "9NBLGGH4QGHW")

    def test_product_injection_and_wrong_hosts(self):
        for value in ("https://evil.test/9NBLGGH4QGHW", "https://apps.microsoft.com.evil.test/9NBLGGH4QGHW",
                      "https://user@apps.microsoft.com/detail/9NBLGGH4QGHW", "x;Remove-Item C:\\", "file:///9NBLGGH4QGHW"):
            with self.assertRaises(core.AppError):
                core.product_id(value)

    def test_url_allowlist(self):
        self.assertTrue(core.download_url(HOST.replace("https:", "http:")).startswith("https:"))
        for url in ("https://delivery.mp.microsoft.com.evil.test/a", "https://evil.test/a",
                    "file:///C:/x", "https://u:p@download.microsoft.com/x", "https://download.microsoft.com:123/a"):
            with self.assertRaises(core.AppError):
                core.download_url(url)

    def test_redirects(self):
        req = urllib.request.Request(HOST)
        handler = core.SafeRedirect()
        for url in ("https://evil.test/payload", HOST.replace("https:", "http:")):
            with self.assertRaises(core.AppError):
                handler.redirect_request(req, None, 302, "", {}, url)
        result = handler.redirect_request(req, None, 302, "", {}, HOST + "?new=1")
        self.assertTrue(result.full_url.endswith("?new=1"))

    def test_parse_filter_and_hash(self):
        p = pkg()
        html = f'<table><tr><td><a href="{HOST}?a=1&amp;b=2">{p.filename}</a></td><td>{"a"*40}</td><td>4.5 MB</td></tr>'
        html += f'<tr><td><a href="{HOST}">{p.filename}.blockmap</a></td></tr>'
        html += f'<tr><td><a href="https://evil.test/a">{pkg("Bad.App").filename}</a></td></tr></table>'
        result = core.parse_packages(html)
        self.assertEqual(len(result), 1)
        self.assertEqual(result[0].sha1, "a"*40)
        self.assertEqual(result[0].size, "4.5 MB")
        self.assertIn("&b=2", result[0].url)

    def test_challenge_not_success(self):
        with self.assertRaisesRegex(core.AppError, "浏览器验证"):
            core.parse_packages('<title>Just a moment...</title>')

    def test_version_and_ambiguous_selection(self):
        options = [pkg(version="1.9.0.0"), pkg(version="1.10.0.0"), pkg(arch="arm64", version="9.0.0.0"),
                   pkg("Microsoft.VCLibs.140.00", version="14.0.0.0")]
        self.assertEqual(core.recommended(options, "x64").version, "1.10.0.0")
        self.assertIsNone(core.recommended(options + [pkg("Another.App")], "x64"))

    def test_download_success(self):
        content = appx()
        p = pkg(sha1=hashlib.sha1(content).hexdigest())
        with tempfile.TemporaryDirectory() as folder:
            path, digest = core.download(p, folder, threading.Event(), lambda *a: None, Opener(content))
            self.assertEqual(path.read_bytes(), content)
            self.assertEqual(digest, hashlib.sha256(content).hexdigest())
            self.assertFalse(list(Path(folder).glob("*.part")))

    def test_download_bad_hash_and_partial_cleanup(self):
        content = appx()
        with tempfile.TemporaryDirectory() as folder:
            with self.assertRaisesRegex(core.AppError, "SHA-1"):
                core.download(pkg(sha1="0"*40), folder, threading.Event(), lambda *a: None, Opener(content))
            self.assertEqual(list(Path(folder).iterdir()), [])

    def test_download_reject_html_and_truncated(self):
        for fake in (Opener(b"<html>error</html>", **{"Content-Type": "text/html"}),
                     Opener(appx(), **{"Content-Length": "99999"})):
            with tempfile.TemporaryDirectory() as folder, self.assertRaises(core.AppError):
                core.download(pkg(), folder, threading.Event(), lambda *a: None, fake)
            self.assertFalse(Path(folder).exists())

    def test_cancellation_removes_partial(self):
        event = threading.Event()
        def emit(kind, data):
            if kind == "progress":
                event.set()
        with tempfile.TemporaryDirectory() as folder:
            with self.assertRaises(core.Cancelled):
                core.download(pkg(), folder, event, emit, Opener(appx()))
            self.assertEqual(list(Path(folder).iterdir()), [])

    def test_expired_link(self):
        class Expired:
            def open(self, *a, **k):
                raise urllib.error.HTTPError(HOST, 403, "expired", {}, None)
        with tempfile.TemporaryDirectory() as folder, self.assertRaisesRegex(core.AppError, "重新解析"):
            core.download(pkg(), folder, threading.Event(), lambda *a: None, Expired())

    def test_bundle_manifest_arch(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "bundle.msixbundle"
            with zipfile.ZipFile(path, "w") as archive:
                archive.writestr("AppxMetadata/AppxBundleManifest.xml", '''<Bundle xmlns="urn:test">
                <Identity Name="Example.App" Publisher="CN=Test"/><Packages>
                <Package Type="application" Architecture="x64" FileName="app.msix"/>
                <Package Type="resource" Architecture="neutral" FileName="resource.msix"/>
                </Packages></Bundle>''')
                archive.writestr("app.msix", appx())
            manifest = core.read_manifest(path, "x64")
            self.assertEqual(manifest.name, "Example.App")
            with self.assertRaisesRegex(core.AppError, "arm64"):
                core.read_manifest(path, "arm64")

    def test_dependency_choice(self):
        dep = {"name": "Microsoft.UI.Xaml.2.8", "version": "8.0.0.0", "arch": "x64"}
        options = [pkg(dep["name"], "9.0.0.0"), pkg(dep["name"], "8.1.0.0"), pkg(dep["name"], "9.1.0.0", "arm64")]
        self.assertEqual(core.dependency_candidate(options, dep, "x64").version, "9.0.0.0")

    def test_bundle_prefers_full_app_and_normalizes_windows_entry_paths(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "bundle.msixbundle"
            with zipfile.ZipFile(path, "w") as archive:
                archive.writestr("AppxMetadata/AppxBundleManifest.xml", '''<Bundle xmlns="urn:test">
                <Identity Name="Example.App" Publisher="CN=Test"/><Packages>
                <Package Type="application" Architecture="x64" IsStub="true" FileName="stub.msix"/>
                <Package Type="application" Architecture="x64" FileName="app\\full.msix"/>
                </Packages></Bundle>''')
                archive.writestr("stub.msix", appx(version="1.0.0.0"))
                archive.writestr("app/full.msix", appx(version="2.0.0.0"))
            self.assertEqual(core.read_manifest(path, "x64").version, "2.0.0.0")

    def test_offline_dependency_graph_and_report(self):
        main, dep = pkg(), pkg("Example.Framework")
        data = {main.filename: appx(deps='<PackageDependency Name="Example.Framework" Publisher="CN=Test" MinVersion="1.0.0.0"/>'),
                dep.filename: appx(name=dep.name, framework=True)}
        calls = []
        def fake_download(package, folder, cancel, emit, *, cache_root=None):
            calls.append(package.filename)
            path = Path(folder) / package.filename
            path.write_bytes(data[package.filename])
            return path, hashlib.sha256(path.read_bytes()).hexdigest()
        with tempfile.TemporaryDirectory() as folder, patch.object(core, "download", fake_download), patch.object(core, "install_packages") as install:
            result = core.offline_workflow(main, [main, dep], folder, "x64", False, threading.Event(), lambda *a: None)
            self.assertIn("下载完成", result)
            self.assertEqual(calls, [main.filename, dep.filename])
            report = json.loads(next(Path(folder).rglob("download-report.json")).read_text(encoding="utf-8"))
            self.assertEqual(len(report["packages"]), 2)
            install.assert_not_called()

    def test_wrong_publisher_blocks_install(self):
        main, dep = pkg(), pkg("Example.Framework")
        def fake_download(package, folder, cancel, emit, *, cache_root=None):
            path = Path(folder) / package.filename
            path.write_bytes(appx(deps='<PackageDependency Name="Example.Framework" Publisher="CN=Good"/>') if package == main
                             else appx(name=dep.name, framework=True, publisher="CN=Bad"))
            return path, hashlib.sha256(path.read_bytes()).hexdigest()
        with tempfile.TemporaryDirectory() as folder, patch.object(core, "download", fake_download), patch.object(core, "install_packages") as install:
            with self.assertRaisesRegex(core.AppError, "发布者"):
                core.offline_workflow(main, [main, dep], folder, core.system_arch(), True, threading.Event(), lambda *a: None)
            install.assert_not_called()

    def test_missing_dependency_blocks_install(self):
        main = pkg()
        def fake_download(package, folder, cancel, emit, *, cache_root=None):
            path = Path(folder) / package.filename
            path.write_bytes(appx(deps='<PackageDependency Name="Missing.Framework" MinVersion="2.0.0.0"/>'))
            return path, hashlib.sha256(path.read_bytes()).hexdigest()
        with tempfile.TemporaryDirectory() as folder, patch.object(core, "download", fake_download), patch.object(core, "install_packages") as install:
            with self.assertRaisesRegex(core.AppError, "缺少依赖"):
                core.offline_workflow(main, [main], folder, core.system_arch(), True, threading.Event(), lambda *a: None)
            install.assert_not_called()

    def test_powershell_data_is_not_executable(self):
        manifest = core.Manifest("Example.App", "1.0.0.0", "CN=Test", "x64", False, [], [])
        evil = "folder'; Write-Output INJECTED; '/file.msix"
        script = core.install_script(evil, [], manifest, {})
        self.assertNotIn("INJECTED", script)
        self.assertNotIn("AllowUnsigned", script)
        self.assertNotIn("ForceApplicationShutdown", script)
        self.assertIn("[IO.File]::OpenRead", script)
        self.assertIn("INSTALL_VERIFIED", script)
        cmd = core.ps_command(script)
        self.assertEqual(cmd[-2], "-EncodedCommand")
        self.assertIn("Add-AppxPackage @options", base64.b64decode(cmd[-1]).decode("utf-16le"))

    def test_install_failure_is_not_success(self):
        manifest = core.Manifest("Example.App", "1.0.0.0", "CN=Test", core.system_arch(), False, [], [])
        with patch.object(core.subprocess, "run", return_value=subprocess.CompletedProcess([], 1, "0x80073CF3", "")):
            with self.assertRaisesRegex(core.AppError, "缺少依赖"):
                core.install_packages("fake.msix", [], manifest, {}, lambda *a: None)


if __name__ == "__main__":
    unittest.main(verbosity=2)
