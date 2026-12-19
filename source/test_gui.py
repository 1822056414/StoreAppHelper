from pathlib import Path
import tempfile
import time
import unittest
from unittest.mock import patch

import app
import core
import i18n
import local_ops
from test_core import appx, pkg


class GuiTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.folder = Path(self.tmp.name)
        self.main = self.folder / "test.msix"
        self.main.write_bytes(appx())
        session = core.SessionLog
        self.logging = patch.object(core, "SessionLog", lambda: session(self.folder / "Logs"))
        self.logging.start()
        self.ui = app.App()
        self.ui.update()

    def tearDown(self):
        self.ui.destroy()
        self.logging.stop()
        self.tmp.cleanup()

    def pump(self):
        until = time.monotonic() + 5
        while self.ui.busy and time.monotonic() < until:
            self.ui.update()
            time.sleep(.01)
        self.assertFalse(self.ui.busy)

    def test_local_first_and_install_requires_check(self):
        self.assertEqual(self.ui.tabs.index("current"), 0)
        self.assertTrue(self.ui.install_btn.instate(["disabled"]))
        self.ui.main_path.set(str(self.main))
        with patch.object(local_ops, "inventory", return_value=[]), patch.object(core, "install_packages") as install:
            self.ui.inspect_local()
            self.pump()
            install.assert_not_called()
        self.assertFalse(self.ui.install_btn.instate(["disabled"]))
        self.assertEqual(self.ui.target_version.get(), "1.2.0.0")
        self.ui.main_path.set("changed.msix")
        self.assertTrue(self.ui.install_btn.instate(["disabled"]))

    def test_missing_dependency_disables_install(self):
        self.main.write_bytes(appx(deps='<PackageDependency Name="Missing.Framework"/>'))
        self.ui.main_path.set(str(self.main))
        with patch.object(local_ops, "inventory", return_value=[]):
            self.ui.inspect_local()
            self.pump()
        self.assertTrue(self.ui.install_btn.instate(["disabled"]))
        self.assertIn("Missing.Framework", self.ui.info.get("1.0", "end"))

    def test_language_switch_reformats_current_plan_and_saves_preference(self):
        self.addCleanup(i18n.set_language, "zh-CN")
        self.main.write_bytes(appx(deps='<PackageDependency Name="Missing.Framework"/>'))
        self.ui.main_path.set(str(self.main))
        self.ui.local_plan = local_ops.analyze(self.main, installed=[])
        self.ui.show_plan(self.ui.local_plan)
        before = self.ui.info.get("1.0", "end")
        with patch.object(app, "language_file", return_value=self.folder / "language.txt"):
            self.ui.change_language("en")
            after = self.ui.info.get("1.0", "end")
            self.assertNotEqual(before, after)
            self.assertIn("Missing.Framework", after)
            self.assertNotIn("缺少依赖", after)
            self.assertTrue(self.ui.install_btn.instate(["disabled"]))
            self.assertEqual(self.ui.main_path.get(), str(self.main))
            i18n.set_language("zh-CN")
            app.load_language()
            self.assertEqual(i18n.get_language(), "en")

    def test_normalizing_path_keeps_extra_dependencies(self):
        self.ui.main_path.set(self.main.as_posix())
        self.ui.extra_paths = [str(self.folder)]
        with patch.object(local_ops, "inventory", return_value=[]):
            self.ui.inspect_local()
            self.pump()
        self.assertEqual(self.ui.extra_paths, [str(self.folder)])

    def test_download_only_has_no_deployment_or_inventory(self):
        self.ui.packages = [pkg()]
        self.ui.render_packages()
        self.ui.output_dir.set(str(self.folder))
        self.ui.force_shutdown.set(True)
        with patch.object(core, "offline_workflow", return_value="下载完成") as download, patch.object(local_ops, "execute") as install, patch.object(local_ops, "inventory") as inventory, patch.object(app.messagebox, "askyesno") as confirm:
            self.ui.download_selected(False)
            self.pump()
        self.assertFalse(download.call_args.args[4])
        install.assert_not_called()
        inventory.assert_not_called()
        confirm.assert_not_called()

    def test_force_default_off_and_cancelling_local_confirmation_stops(self):
        self.assertFalse(self.ui.force_shutdown.get())
        self.ui.local_plan = local_ops.analyze(self.main, installed=[])
        with patch.object(local_ops, "execute") as execute, patch.object(app.messagebox, "askyesno", return_value=False) as confirm:
            self.ui.force_local_box.invoke()
            execute.assert_not_called()
            self.assertTrue(self.ui.force_shutdown.get())
            self.ui.install_local()
            confirm.assert_called_once()
            execute.assert_not_called()
            self.assertFalse(self.ui.busy)

    def test_local_confirmation_passes_force_option_and_normal_does_not_prompt(self):
        plan = local_ops.analyze(self.main, installed=[])
        for enabled in (False, True):
            self.ui.local_plan = plan
            self.ui.force_shutdown.set(enabled)
            with patch.object(app.messagebox, "askyesno", return_value=True) as confirm, patch.object(local_ops, "execute", return_value="安装成功") as execute, patch.object(local_ops, "analyze", return_value=plan):
                self.ui.install_local()
                self.assertTrue(self.ui.force_local_box.instate(["disabled"]))
                self.pump()
                self.assertIs(execute.call_args.kwargs["force_shutdown"], enabled)
                self.assertEqual(confirm.call_count, int(enabled))

    def test_online_confirmation_cancel_and_force_propagation(self):
        plan = local_ops.analyze(self.main, installed=[])
        self.ui.packages = [pkg()]
        self.ui.render_packages()
        self.ui.output_dir.set(str(self.folder))
        self.ui.force_shutdown.set(True)
        with patch.object(app.messagebox, "askyesno", return_value=False), patch.object(core, "offline_workflow") as download:
            self.ui.download_selected(True)
            download.assert_not_called()
        def downloaded(*args, **kwargs):
            args[6]("folder", str(self.folder))
            return "下载完成"
        with patch.object(app.messagebox, "askyesno", return_value=True), patch.object(core, "offline_workflow", side_effect=downloaded), patch.object(local_ops, "inventory", return_value=[]), patch.object(local_ops, "analyze", return_value=plan), patch.object(local_ops, "execute", return_value="安装成功") as execute:
            self.ui.download_selected(True)
            self.assertTrue(self.ui.force_online_box.instate(["disabled"]))
            self.pump()
            self.assertTrue(execute.call_args.kwargs["force_shutdown"])

    def test_terminal_failure_clears_deploying_status(self):
        self.ui.detail_status.set("部署中，请等待完成。")
        self.ui.busy = True
        self.ui.emit("error", "0x80073d02")
        with patch.object(app.messagebox, "showerror"):
            self.pump()
        self.assertEqual(self.ui.detail_status.get(), "")

    def test_controls_fit_both_tabs(self):
        ui = self.ui
        for geometry in ("1080x800", "920x720"):
            ui.geometry(geometry)
            for tab in (0, 1):
                ui.tabs.select(tab)
                ui.update()
                controls = [ui.cancel_btn]
                controls += [ui.local_entry, ui.pick_btn, ui.info, ui.add_files_btn, ui.add_folder_btn, ui.check_btn, ui.install_btn, ui.force_local_box] if tab == 0 else [ui.entry, ui.tree, ui.folder_entry, ui.resolve_btn, ui.import_btn, ui.route_btn, ui.download_btn, ui.offline_install_btn, ui.force_online_box]
                for widget in controls:
                    self.assertTrue(widget.winfo_ismapped())
                    x, y = widget.winfo_rootx() - ui.winfo_rootx(), widget.winfo_rooty() - ui.winfo_rooty()
                    self.assertGreaterEqual(x, 0)
                    self.assertGreaterEqual(y, 0)
                    self.assertLessEqual(x + widget.winfo_width(), ui.winfo_width(), (geometry, tab, str(widget)))
                    self.assertLessEqual(y + widget.winfo_height(), ui.winfo_height(), (geometry, tab, str(widget)))
                self.assertGreaterEqual((ui.info if tab == 0 else ui.tree).winfo_height(), 100)


if __name__ == "__main__":
    unittest.main(verbosity=2)
