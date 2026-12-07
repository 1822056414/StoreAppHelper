from pathlib import Path
import tempfile
import time
import unittest
from unittest.mock import patch

import app
import core
import local_ops
import store_search
from test_core import pkg


class SearchGuiTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        session = core.SessionLog
        self.logging = patch.object(core, "SessionLog", lambda: session(self.tmp.name))
        self.logging.start()
        self.ui = app.App()
        self.ui.update()
        self.result = store_search.SearchResult("9NBLGGH4QGHW", "Microsoft Sticky Notes", "Microsoft Corporation", "便签")

    def tearDown(self):
        self.ui.destroy()
        self.logging.stop()
        self.tmp.cleanup()

    def pump(self):
        deadline = time.monotonic() + 4
        while self.ui.busy and time.monotonic() < deadline:
            self.ui.update()
            time.sleep(.01)
        self.assertFalse(self.ui.busy)

    def test_name_search_requires_selection_then_only_resolves(self):
        self.ui.input_url.set("便签")
        with patch.object(store_search, "search_apps", return_value=[self.result]) as search, patch.object(core, "resolve", return_value=[pkg()]) as resolve, patch.object(local_ops, "execute") as deploy:
            self.ui.resolve_app()
            self.pump()
            self.assertEqual(search.call_args.args[0], "便签")
            dialog = self.ui.search_dialog
            self.assertTrue(dialog.winfo_exists())
            self.assertEqual(dialog.tree.selection(), ())
            self.assertTrue(dialog.choose_btn.instate(["disabled"]))
            resolve.assert_not_called()
            dialog.tree.selection_set("0")
            dialog.selection_changed()
            self.assertFalse(dialog.choose_btn.instate(["disabled"]))
            dialog.choose()
            self.pump()
            self.assertEqual(self.ui.input_url.get(), self.result.url)
            self.assertEqual(resolve.call_args.args[0], self.result.product_id)
            deploy.assert_not_called()

    def test_twelve_letter_name_is_searched_not_treated_as_product_id(self):
        self.ui.input_url.set("VisualStudio")
        with patch.object(store_search, "search_apps", return_value=[]) as search, patch.object(core, "resolve") as resolve:
            self.ui.resolve_app()
            self.pump()
            search.assert_called_once()
            resolve.assert_not_called()
        self.assertIn("没有找到", self.ui.search_dialog.details.get("1.0", "end"))

    def test_existing_link_and_raw_product_id_still_resolve(self):
        for value in (self.result.product_id, self.result.url):
            self.ui.input_url.set(value)
            with patch.object(store_search, "search_apps") as search, patch.object(core, "resolve", return_value=[pkg()]) as resolve:
                self.ui.resolve_app()
                self.pump()
                search.assert_not_called()
                self.assertEqual(resolve.call_args.args[0], self.result.product_id)

    def test_invalid_website_does_not_become_name_query(self):
        self.ui.input_url.set("https://evil.example/download")
        with patch.object(store_search, "search_apps") as search, patch.object(core, "resolve") as resolve, patch.object(app.messagebox, "showerror") as error:
            self.ui.resolve_app()
            search.assert_not_called()
            resolve.assert_not_called()
            error.assert_called_once()

    def test_cancelled_result_is_not_shown_or_selected(self):
        def search(*args):
            self.ui.cancel_event.set()
            return [self.result]
        self.ui.input_url.set("便签")
        with patch.object(store_search, "search_apps", side_effect=search), patch.object(core, "resolve") as resolve:
            self.ui.resolve_app()
            self.pump()
            self.assertIsNone(self.ui.search_dialog)
            resolve.assert_not_called()

    def test_unsupported_store_entry_can_open_official_page_but_not_resolve(self):
        result = store_search.SearchResult("XPFCKBRNFZQ62G", "微信", "Tencent")
        chosen = []
        dialog = app.SearchResultsDialog(self.ui, "微信", [result], chosen.append)
        dialog.tree.selection_set("0")
        dialog.selection_changed()
        self.assertTrue(dialog.choose_btn.instate(["disabled"]))
        with patch.object(app.webbrowser, "open") as browser:
            dialog.open_selected()
            browser.assert_called_once_with(result.url)
        dialog.choose()
        self.assertEqual(chosen, [])
        self.assertTrue(dialog.winfo_exists())

    def test_search_failure_shows_error_and_browser_fallback_uses_query(self):
        self.ui.input_url.set("微信 & chat")
        with patch.object(store_search, "search_apps", side_effect=core.AppError("搜索服务连接失败")), patch.object(app.messagebox, "showerror") as error:
            self.ui.resolve_app()
            self.pump()
            error.assert_called_once()
            self.assertIsNone(self.ui.search_dialog)
        with patch.object(app.webbrowser, "open") as browser:
            self.ui.open_web_search()
            self.assertEqual(browser.call_args.args[0], store_search.browser_search_url("微信 & chat"))

    def test_search_dialog_controls_fit_small_window(self):
        dialog = app.SearchResultsDialog(self.ui, "测试应用", [self.result], lambda *_: None)
        dialog.geometry("780x460")
        dialog.update()
        for widget in (dialog.tree, dialog.details, dialog.choose_btn, dialog.open_btn):
            x = widget.winfo_rootx() - dialog.winfo_rootx()
            y = widget.winfo_rooty() - dialog.winfo_rooty()
            self.assertGreaterEqual(x, 0)
            self.assertGreaterEqual(y, 0)
            self.assertLessEqual(x + widget.winfo_width(), dialog.winfo_width())
            self.assertLessEqual(y + widget.winfo_height(), dialog.winfo_height())

    def test_result_dialog_waits_until_worker_has_completed(self):
        self.ui.busy = True
        self.ui.emit("search_results", ("便签", [self.result]))
        self.ui.after_cancel(self.ui._after_id)
        self.ui.drain()
        self.assertIsNone(self.ui.search_dialog)
        self.assertTrue(self.ui.busy)
        self.ui.emit("done", "搜索完成")
        self.pump()
        self.assertTrue(self.ui.search_dialog.winfo_exists())
        self.assertFalse(self.ui.busy)


if __name__ == "__main__":
    unittest.main(verbosity=2)
