from dataclasses import replace
from pathlib import Path
import tempfile
import threading
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import app
import core
from test_core import pkg


class RouteGuiTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.folder = Path(tmp.name)
        session_log = core.SessionLog
        mock_log = patch.object(core, "SessionLog", lambda: session_log(self.folder))
        mock_log.start()
        self.addCleanup(mock_log.stop)
        self.ui = app.App()
        self.addCleanup(self.ui.destroy)
        self.ui.output_dir.set(str(self.folder))
        self.ui.tabs.select(1)
        self.ui.update()
        self.main = pkg(sha1="1" * 40)
        self.other = pkg(version="2.0.0.0")
        self.route = SimpleNamespace(id="a" * 64, label="HTTPS download.windowsupdate.com", recommended=True)

    def pump(self):
        deadline = time.monotonic() + 4
        while self.ui.busy and time.monotonic() < deadline:
            self.ui.update()
            time.sleep(.01)
        self.assertFalse(self.ui.busy)

    def select_packages(self, *packages):
        self.ui.packages = list(packages)
        self.ui.render_packages()
        self.ui.update()

    def select(self, package):
        self.ui.tree.selection_set(next(key for key, value in self.ui.rows.items() if value == package))
        self.ui.update()

    def test_route_dialog_applies_selected_id_and_supports_automatic(self):
        self.assertTrue(self.ui.route_btn.instate(["disabled"]))
        self.select_packages(self.main)
        self.assertFalse(self.ui.route_btn.instate(["disabled"]))
        with patch.object(core, "available_routes", return_value=[self.route]) as available:
            self.ui.show_routes()
            self.pump()
            dialog = self.ui.route_dialog
            self.assertEqual(dialog.tree.selection(), ("auto",))
            dialog.tree.selection_set(self.route.id)
            dialog.choose()
            self.ui.show_routes()
            self.pump()
            self.assertEqual(self.ui.route_dialog.tree.selection(), (self.route.id,))
            available.assert_called_with(self.main, self.ui.cancel_event, test=True)
            self.ui.route_dialog.destroy()

        with patch.object(core, "offline_workflow", return_value="下载完成") as download:
            self.assertEqual(self.ui.download_connections.get(), 4)
            settings = self.ui.nametowidget(self.ui.menu.entrycget(self.ui.download_menu_index, "menu"))
            settings.invoke(2)
            self.ui.download_selected(False)
            self.pump()
            self.assertEqual(download.call_args.kwargs["route_choice"], self.route.id)
            self.assertEqual(download.call_args.kwargs["max_connections"], 16)

            self.ui.apply_route(self.ui.route_key(self.main), None)
            self.ui.download_selected(False)
            self.pump()
            self.assertIsNone(download.call_args.kwargs["route_choice"])

    def test_choice_is_scoped_to_package_and_survives_new_signed_link(self):
        self.select_packages(self.main)
        self.ui.apply_route(self.ui.route_key(self.main), self.route)
        refreshed = replace(self.main, url=self.main.url + "?new-signature")
        self.select_packages(refreshed, self.other)
        with patch.object(core, "offline_workflow", return_value="下载完成") as download:
            self.select(refreshed)
            self.ui.download_selected(False)
            self.pump()
            self.assertEqual(download.call_args.kwargs["route_choice"], self.route.id)

            self.select(self.other)
            self.ui.download_selected(False)
            self.pump()
            self.assertIsNone(download.call_args.kwargs["route_choice"])

    def test_closed_or_stale_search_never_applies_route(self):
        self.select_packages(self.main, self.other)
        self.select(self.main)
        release = threading.Event()

        def find_routes(*args, **kwargs):
            release.wait(2)
            return [self.route]

        with patch.object(core, "available_routes", side_effect=find_routes):
            self.ui.show_routes()
            try:
                self.select(self.other)
            finally:
                release.set()
            self.pump()
        self.assertIsNone(self.ui.route_dialog)
        self.assertFalse(self.ui.route_choices)

        with patch.object(core, "available_routes", return_value=[self.route]):
            self.ui.show_routes()
            self.ui.cancel()
            self.pump()
        self.assertIsNone(self.ui.route_dialog)
        self.assertFalse(self.ui.route_choices)

    def test_missing_fixed_route_requires_an_explicit_new_choice(self):
        self.select_packages(self.main)
        self.ui.apply_route(self.ui.route_key(self.main), self.route)
        self.ui.show_route_choices(self.main, [])
        self.assertEqual(self.ui.route_dialog.tree.selection(), ())
        self.assertTrue(self.ui.route_dialog.choose_btn.instate(["disabled"]))
        self.ui.route_dialog.destroy()
        self.assertEqual(self.ui.route_choices[self.ui.route_key(self.main)].id, self.route.id)


if __name__ == "__main__":
    unittest.main()
