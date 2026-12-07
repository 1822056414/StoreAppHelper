import base64
import dataclasses
import json
from pathlib import Path
import subprocess
import tempfile
import threading
import unittest
from unittest.mock import patch

import core
import local_ops as local
from test_core import appx


def installed(name="Example.App", version="1.0.0.0", publisher="CN=Test", arch="x64", framework=False, status="Ok"):
    return dict(name=name, version=version, publisher=publisher, arch=arch, framework=framework, status=status)


class LocalTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.folder = Path(self.tmp.name)
        self.main = self.folder / "应用新版.msix"
        self.main.write_bytes(appx())

    def tearDown(self):
        self.tmp.cleanup()

    def write(self, filename, **kwargs):
        path = self.folder / filename
        path.write_bytes(appx(**kwargs))
        return path

    def test_new_update_same_and_newer(self):
        self.assertEqual(local.analyze(self.main, installed=[]).action, "安装")
        plan = local.analyze(self.main, installed=[installed()])
        self.assertEqual(plan.action, "更新")
        self.assertTrue(plan.ready)
        self.assertEqual(plan.current, "1.0.0.0")
        for version, action in (("1.2.0.0", "已是同版"), ("1.10.0.0", "本机版本更高")):
            plan = local.analyze(self.main, installed=[installed(version=version)])
            self.assertEqual(plan.action, action)
            self.assertFalse(plan.ready)
            with self.assertRaises(core.AppError):
                local.execute(plan, lambda *args: None)

    def test_same_version_broken_registration_can_redeploy(self):
        plan = local.analyze(self.main, installed=[installed(version="1.2.0.0", status="Modified")])
        self.assertEqual(plan.action, "重新部署")
        self.assertTrue(plan.ready)

    def test_dependency_installed_or_local_or_missing(self):
        self.main.write_bytes(appx(deps='<PackageDependency Name="Example.Framework" Publisher="CN=Test" MinVersion="2.0.0.0"/>'))
        plan = local.analyze(self.main, installed=[installed("Example.Framework", "2.1.0.0", framework=True)])
        self.assertTrue(plan.ready)
        self.assertEqual(plan.dependencies, [])
        self.assertIn("已满足依赖", "\n".join(plan.notes))
        plan = local.analyze(self.main, installed=[installed("Example.Framework", "1.0.0.0", framework=True)])
        self.assertFalse(plan.ready)
        self.assertIn("缺少依赖", plan.issues[0])
        dep = self.write("renamed.appx", name="Example.Framework", framework=True, version="2.5.0.0")
        plan = local.analyze(self.main, installed=[])
        self.assertTrue(plan.ready)
        self.assertEqual(plan.dependencies, [dep])
        self.assertEqual(set(plan.hashes), {dep, self.main})

    def test_wrong_publisher_architecture_and_not_framework_are_not_dependencies(self):
        self.main.write_bytes(appx(deps='<PackageDependency Name="Example.Framework" Publisher="CN=Test" MinVersion="1.0.0.0"/>'))
        self.write("wrong-publisher.appx", name="Example.Framework", framework=True, publisher="CN=Other")
        self.write("wrong-arch.appx", name="Example.Framework", framework=True, arch="x86")
        self.write("not-framework.appx", name="Example.Framework", framework=False)
        plan = local.analyze(self.main, installed=[installed("Example.Framework", framework=True, publisher="CN=Other")])
        self.assertFalse(plan.ready)
        self.assertEqual(plan.dependencies, [])

    def test_recursive_dependency_order_and_cycle(self):
        self.main.write_bytes(appx(deps='<PackageDependency Name="Framework.One"/>'))
        one = self.write("one.appx", name="Framework.One", framework=True, deps='<PackageDependency Name="Framework.Two"/>')
        two = self.write("two.appx", name="Framework.Two", framework=True)
        self.assertEqual(local.analyze(self.main, installed=[]).dependencies, [two, one])
        two.write_bytes(appx(name="Framework.Two", framework=True, deps='<PackageDependency Name="Framework.One"/>'))
        with self.assertRaisesRegex(core.AppError, "循环依赖"):
            local.analyze(self.main, installed=[])

    def test_additional_folder_and_os_minimum(self):
        self.main.write_bytes(appx(deps='<PackageDependency Name="Example.Framework"/>'))
        depfolder = self.folder / "libs"
        depfolder.mkdir()
        (depfolder / "library.appx").write_bytes(appx(name="Example.Framework", framework=True))
        self.assertFalse(local.analyze(self.main, installed=[]).ready)
        self.assertTrue(local.analyze(self.main, [depfolder], installed=[]).ready)
        with patch.object(local.platform, "win32_ver", return_value=("10", "10.0.10000", "", "")):
            self.assertFalse(local.analyze(self.main, [depfolder], installed=[]).ready)

    def test_invalid_resource_and_architecture(self):
        path = self.folder / "broken.msix"
        path.write_text("not a package")
        with self.assertRaises(core.AppError):
            local.analyze(path, installed=[])
        self.main.write_bytes(appx(arch="arm64"))
        with patch.object(core, "supported_arches", return_value=("x64", "x86")), self.assertRaises(core.AppError):
            local.analyze(self.main, installed=[])
        with patch.object(local, "read_local", return_value=dataclasses.replace(core.Manifest("Example.App", "1.0.0.0", "CN=Test", "x64", False, [], []), resource=True)):
            with self.assertRaisesRegex(core.AppError, "资源包"):
                local.analyze(self.main, installed=[])

    def test_x86_on_x64_and_publisher_conflict(self):
        self.main.write_bytes(appx(arch="x86"))
        with patch.object(core, "supported_arches", return_value=("x64", "x86")):
            self.assertTrue(local.analyze(self.main, installed=[]).ready)
        self.main.write_bytes(appx())
        self.assertFalse(local.analyze(self.main, installed=[installed(publisher="CN=Other")]).ready)

    def test_inventory_failure_is_not_uninstalled(self):
        with patch.object(local.subprocess, "run", return_value=subprocess.CompletedProcess([], 1, "", "access denied")):
            with self.assertRaisesRegex(core.AppError, "无法读取"):
                local.analyze(self.main)
        with patch.object(local.subprocess, "run", return_value=subprocess.CompletedProcess([], 0, "[]", "")):
            self.assertTrue(local.analyze(self.main).ready)

    def test_cancel_does_not_install(self):
        cancel = threading.Event()
        cancel.set()
        with patch.object(core, "install_packages") as deploy:
            with self.assertRaises(core.Cancelled):
                local.analyze(self.main, installed=[], cancel=cancel)
            deploy.assert_not_called()

    def test_inspection_never_deploys_and_execute_passes_reviewed_hashes(self):
        with patch.object(core, "install_packages", return_value="ok") as deploy:
            plan = local.analyze(self.main, installed=[])
            deploy.assert_not_called()
            self.assertEqual(local.execute(plan, lambda *args: None), "ok")
            self.assertEqual(deploy.call_args.args[:4], (self.main, [], plan.manifest, plan.hashes))
            self.assertFalse(deploy.call_args.kwargs["force_shutdown"])
            local.execute(plan, lambda *args: None, force_shutdown=True)
            self.assertTrue(deploy.call_args.kwargs["force_shutdown"])

    def test_changed_file_is_blocked_by_real_powershell_before_deployment(self):
        plan = local.analyze(self.main, installed=[])
        self.main.write_bytes(appx(version="2.0.0.0"))
        # Run only the pre-deployment hash-check fragment against a deliberately changed fixture.
        script = core.install_script(plan.main, [], plan.manifest, plan.hashes)
        before_deploy = script.split("    $existing =")[0] + "\n} catch { Write-Output $_; exit 7 }"
        result = subprocess.run(core.ps_command(before_deploy), capture_output=True, encoding="utf-8", errors="replace", creationflags=subprocess.CREATE_NO_WINDOW)
        self.assertEqual(result.returncode, 7)
        self.assertIn("发生变化", result.stdout)

    def test_session_log_and_unwritable_directory(self):
        log = core.SessionLog(self.folder / "Logs")
        self.assertTrue(log.append("检查完成"))
        self.assertIn("检查完成", log.path.read_text(encoding="utf-8-sig"))
        bad = core.SessionLog(self.main / "Logs")
        self.assertFalse(bad.append("event"))


if __name__ == "__main__":
    unittest.main(verbosity=2)
