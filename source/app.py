"""Local APPX/MSIX installation and updates, with optional package download."""
import ctypes
import os
from pathlib import Path
import queue
import re
import sys
import tempfile
import threading
import time
import tkinter as tk
from tkinter import filedialog, messagebox, scrolledtext, ttk
import webbrowser

import core
import local_ops
import remote_ops
import store_search
from i18n import LANGUAGES, get_language, set_language, tr


BG, WHITE, INK, MUTED, BLUE = "#f2f5fa", "#ffffff", "#142337", "#61738c", "#245ce6"

def app_title():
    return tr("应用安装与更新助手 {version}", version=core.APP_VERSION)


def package_types():
    return [(tr("应用安装包"), "*.appx *.msix *.appxbundle *.msixbundle"), (tr("所有文件"), "*.*")]


def size_window(window, preferred, minimum):
    scale = max(1, window.winfo_fpixels("1i") / 120)
    available = (window.winfo_screenwidth() - 24, window.winfo_screenheight() - 88)

    def fit(size):
        return tuple(min(round(value * scale), bound) for value, bound in zip(size, available))

    window.minsize(*fit(minimum))
    width, height = fit(preferred)
    window.geometry(f"{width}x{height}")


def language_file():
    return Path(os.environ.get("LOCALAPPDATA") or Path.home()) / "StoreAppHelper" / "language.txt"


def load_language():
    try:
        set_language(language_file().read_text(encoding="utf-8").strip())
    except (OSError, ValueError):
        set_language("zh-CN")


def save_language(code):
    path = language_file()
    path.parent.mkdir(parents=True, exist_ok=True)
    stream = tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent, delete=False)
    temp_path = Path(stream.name)
    try:
        with stream:
            stream.write(code + "\n")
        temp_path.replace(path)
    finally:
        temp_path.unlink(missing_ok=True)


class SearchResultsDialog(tk.Toplevel):
    def __init__(self, parent, query, results, on_choose):
        super().__init__(parent)
        self.title(tr("选择搜索到的应用"))
        size_window(self, (900, 520), (780, 460))
        self.transient(parent)
        self.query, self.results, self.on_choose = query, list(results), on_choose
        body = ttk.Frame(self, padding=16)
        body.pack(fill="both", expand=True)
        ttk.Label(body, text=tr("“{query}” · {count} 个结果", query=query, count=len(results)), font=("Microsoft YaHei UI", 12, "bold"), wraplength=740).pack(anchor="w")
        ttk.Label(body, text=tr("请核对名称和发布者；支持解析的条目可直接获取安装包，其余条目可打开商店页。"), foreground=MUTED, wraplength=740).pack(anchor="w", pady=(6, 10))
        bottom = ttk.Frame(body)
        bottom.pack(side="bottom", fill="x")
        self.details = scrolledtext.ScrolledText(bottom, height=4, state="disabled", wrap="word", font=("Microsoft YaHei UI", 9), relief="flat", padx=8, pady=8)
        self.details.pack(fill="x", pady=10)
        self._details(tr("没有找到应用。可换一个名称，或点击“网页搜索”在微软商店网页查找。") if not results else tr("选中一个结果，查看商店链接。搜索和解析不会自动安装。"))
        actions = ttk.Frame(bottom)
        actions.pack(fill="x")
        ttk.Button(actions, text=tr("网页搜索"), command=lambda: webbrowser.open(store_search.browser_search_url(query))).pack(side="left")
        self.open_btn = ttk.Button(actions, text=tr("打开商店页"), command=self.open_selected, state="disabled")
        self.open_btn.pack(side="left", padx=8)
        self.choose_btn = ttk.Button(actions, text=tr("选择并解析"), command=self.choose, style="Primary.TButton", state="disabled")
        self.choose_btn.pack(side="right")
        ttk.Button(actions, text=tr("取消"), command=self.destroy).pack(side="right", padx=8)
        table = ttk.Frame(body)
        table.pack(fill="both", expand=True)
        self.tree = ttk.Treeview(table, columns=("name", "publisher", "id"), show="headings", selectmode="browse", height=7)
        for key, title, width in (("name", tr("应用名称"), 370), ("publisher", tr("发布者"), 260), ("id", tr("商店编号"), 150)):
            self.tree.heading(key, text=title)
            self.tree.column(key, width=width, minwidth=100, stretch=key != "id")
        self.tree.pack(side="left", fill="both", expand=True)
        scrollbar = ttk.Scrollbar(table, orient="vertical", command=self.tree.yview)
        scrollbar.pack(side="right", fill="y")
        self.tree.configure(yscrollcommand=scrollbar.set)
        for i, item in enumerate(results):
            self.tree.insert("", "end", iid=str(i), values=(item.name, item.publisher or tr("未提供"), item.product_id))
        self.tree.bind("<<TreeviewSelect>>", self.selection_changed)
        self.tree.bind("<Double-1>", self.choose)
        self.tree.bind("<Return>", self.choose)
        self.bind("<Escape>", lambda *_: self.destroy())
        self.grab_set()
        self.tree.focus_set()

    def selected(self):
        keys = self.tree.selection()
        return self.results[int(keys[0])] if keys else None

    def _details(self, text):
        self.details.configure(state="normal")
        self.details.delete("1.0", "end")
        self.details.insert("end", text)
        self.details.configure(state="disabled")

    def selection_changed(self, *_):
        selected = self.selected()
        self.choose_btn.configure(state="normal" if selected and selected.supports_package_download else "disabled")
        self.open_btn.configure(state="normal" if selected else "disabled")
        if selected:
            note = "" if selected.supports_package_download else tr("\n此条目暂不支持本助手的安装包解析，请点击“打开商店页”获取。")
            self._details(selected.name + "\n" + tr("发布者：{publisher}", publisher=selected.publisher or tr("未提供")) + note + "\n" + selected.url + ("\n" + selected.description if selected.description else ""))

    def open_selected(self):
        selected = self.selected()
        if selected:
            webbrowser.open(selected.url)

    def choose(self, *_):
        selected = self.selected()
        if selected and selected.supports_package_download:
            self.destroy()
            self.on_choose(selected)
        return "break"


class RouteChoiceDialog(tk.Toplevel):
    def __init__(self, parent, filename, routes, current, on_choose, on_refresh):
        super().__init__(parent)
        self.title(tr("下载路线"))
        size_window(self, (810, 390), (675, 355))
        self.transient(parent)
        self.on_choose, self.on_refresh = on_choose, on_refresh
        self.choices = {"auto": None, **{route.id: route for route in routes}}
        body = ttk.Frame(self, padding=16)
        body.pack(fill="both", expand=True)
        ttk.Label(body, text=filename, wraplength=620,
                  font=("Microsoft YaHei UI", 11, "bold")).pack(anchor="w")
        hint = ("上次选择的路线当前不可用，请重新选择。" if current and current.id not in self.choices
                else "为当前安装包选择路线。依赖包继续自动选路。")
        ttk.Label(body, text=tr(hint), wraplength=620, foreground=MUTED).pack(anchor="w", pady=(6, 10))
        actions = ttk.Frame(body)
        actions.pack(side="bottom", fill="x", pady=(10, 0))
        ttk.Button(actions, text=tr("刷新路线"), command=self.refresh).pack(side="left")
        self.choose_btn = ttk.Button(actions, text=tr("使用此路线"), command=self.choose, style="Primary.TButton")
        self.choose_btn.pack(side="right")
        ttk.Button(actions, text=tr("取消"), command=self.destroy).pack(side="right", padx=8)
        listing = ttk.Frame(body)
        listing.pack(fill="both", expand=True)
        self.tree = ttk.Treeview(listing, columns=("route",), show="headings", selectmode="browse", height=5)
        self.tree.heading("route", text=tr("下载路线"))
        self.tree.column("route", minwidth=200, stretch=True)
        self.tree.pack(side="left", fill="both", expand=True)
        scrollbar = ttk.Scrollbar(listing, orient="vertical", command=self.tree.yview)
        scrollbar.pack(side="right", fill="y")
        self.tree.configure(yscrollcommand=scrollbar.set)
        self.tree.insert("", "end", iid="auto", values=(tr("自动选择（推荐）"),))
        for route in routes:
            label = f"{route.label}  ·  {tr('测速首选')}" if route.recommended else route.label
            self.tree.insert("", "end", iid=route.id, values=(label,))
        self.tree.bind("<<TreeviewSelect>>", self.selection_changed)
        self.tree.bind("<Double-1>", lambda event: self.choose() if self.tree.identify_row(event.y) else None)
        self.tree.bind("<Return>", self.choose)
        self.bind("<Escape>", lambda *_: self.destroy())
        key = current.id if current else "auto"
        if key in self.choices:
            self.tree.selection_set(key)
            self.tree.focus(key)
            self.tree.see(key)
        self.selection_changed()
        self.grab_set()
        self.tree.focus_set()

    def selection_changed(self, *_):
        self.choose_btn.configure(state="normal" if self.tree.selection() else "disabled")

    def choose(self, *_):
        selection = self.tree.selection()
        if selection:
            choice = self.choices[selection[0]]
            self.destroy()
            self.on_choose(choice)
        return "break"

    def refresh(self):
        self.destroy()
        self.on_refresh()


class App(tk.Tk):
    def __init__(self):
        super().__init__()
        self.title(app_title())
        size_window(self, (1080, 800), (920, 720))
        self.configure(bg=BG)
        self.option_add("*Font", ("Microsoft YaHei UI", 10))
        self.events = queue.Queue()
        self.cancel_event = threading.Event()
        self.busy = self.installing = self.cancellable = False
        self.local_plan = None
        self.extra_paths = []
        self.packages, self.rows = [], {}
        self.result_context = None
        self.search_dialog = None
        self.pending_search_results = None
        self.route_choices = {}
        self.route_dialog = None
        self.pending_route_results = None
        self.latest_folder = None
        self.log_lines = []
        self.session_log = core.SessionLog()
        self.main_path = tk.StringVar()
        self.extra_label = tk.StringVar(value=tr("自动检查主包所在目录；本机已有的依赖会自动识别。"))
        self.current_version = tk.StringVar(value="—")
        self.target_version = tk.StringVar(value="—")
        self.plan_action = tk.StringVar(value=tr("等待选择安装包"))
        self.force_shutdown = tk.BooleanVar(value=False)
        self.input_url = tk.StringVar()
        self.arch = tk.StringVar(value=core.system_arch())
        self.download_connections = tk.IntVar(value=core.DEFAULT_CONNECTIONS)
        self.ring = tk.StringVar(value="Retail")
        self.output_dir = tk.StringVar(value=str(Path.home() / "Downloads" / "StoreAppHelper"))
        self.status = tk.StringVar(value=tr("就绪 · 选择已下载的安装包，即可检查安装或更新"))
        self.detail_status = tk.StringVar()
        self.widgets = []
        self._style()
        self._build()
        self._build_log()
        self.main_path.trace_add("write", self.invalidate_plan)
        self.input_url.trace_add("write", self.input_changed)
        self.ring.trace_add("write", self.channel_changed)
        self.arch.trace_add("write", lambda *_: self.render_packages())
        self.protocol("WM_DELETE_WINDOW", self.close)
        self._after_id = self.after(100, self.drain)
        self.log(tr("就绪。安装与更新均使用本地 Add-AppxPackage；选择文件后先检查版本和依赖。"))
        if self.session_log.path:
            self.log(tr("本次日志：{path}", path=self.session_log.path))
        self.refresh_buttons()

    def _style(self):
        s = ttk.Style(self)
        s.theme_use("clam")
        s.configure("TFrame", background=BG)
        s.configure("Card.TFrame", background=WHITE)
        s.configure("TLabel", background=BG, foreground=INK)
        s.configure("Card.TLabel", background=WHITE, foreground=INK)
        s.configure("Sub.TLabel", background=WHITE, foreground=MUTED, font=("Microsoft YaHei UI", 9))
        s.configure("TButton", padding=(12, 8), background=WHITE, foreground=INK, borderwidth=1)
        s.map("TButton", background=[("active", "#e8eefb")], foreground=[("disabled", "#9ba9bc")])
        s.configure("Primary.TButton", background=BLUE, foreground=WHITE, borderwidth=0)
        s.map("Primary.TButton", background=[("disabled", "#bbc9ed"), ("active", "#1849be")], foreground=[("disabled", WHITE)])
        s.configure("TEntry", padding=7, fieldbackground=WHITE)
        s.configure("TCombobox", padding=5, fieldbackground=WHITE)
        s.configure("TCheckbutton", background=WHITE, foreground=INK)
        s.configure("TNotebook", background=BG, borderwidth=0)
        s.configure("TNotebook.Tab", padding=(24, 8), background="#e6ecf6", foreground=MUTED)
        s.map("TNotebook.Tab", background=[("selected", WHITE)], foreground=[("selected", BLUE)])
        s.configure("Treeview", background=WHITE, fieldbackground=WHITE, foreground=INK, rowheight=30, borderwidth=0)
        s.configure("Treeview.Heading", background="#edf2fa", foreground=MUTED, padding=8)
        s.configure("Horizontal.TProgressbar", background=BLUE, troughcolor="#e6ecf7", borderwidth=0)

    def button(self, parent, text, command, primary=False, **pack):
        widget = ttk.Button(parent, text=text, command=command, style="Primary.TButton" if primary else "TButton")
        widget.pack(**pack)
        self.widgets.append(widget)
        return widget

    def _build(self):
        self.menu = tk.Menu(self, tearoff=False)
        self.language_choice = tk.StringVar(value=get_language())
        languages = tk.Menu(self.menu, tearoff=False)
        for code, label in LANGUAGES.items():
            languages.add_radiobutton(label=label, value=code, variable=self.language_choice,
                                      command=lambda selection=code: self.change_language(selection))
        self.menu.add_cascade(label=tr("语言"), menu=languages)
        downloads = tk.Menu(self.menu, tearoff=False)
        for count in core.DOWNLOAD_CONNECTION_OPTIONS:
            downloads.add_radiobutton(label=tr("最多 {count} 个并行连接", count=count),
                                      value=count, variable=self.download_connections)
        self.menu.add_cascade(label=tr("下载设置"), menu=downloads)
        self.download_menu_index = self.menu.index("end")
        self.menu.add_command(label=tr("关于"), command=self.about)
        self.configure(menu=self.menu)
        self.content = ttk.Frame(self)
        self.content.pack(fill="both", expand=True)
        header = tk.Frame(self.content, bg="#14283f")
        header.pack(fill="x")
        titles = tk.Frame(header, bg="#14283f")
        titles.pack(side="left", padx=24, pady=7)
        tk.Label(titles, text=f"StoreAppHelper {core.APP_VERSION}", bg="#14283f", fg=WHITE, font=("Microsoft YaHei UI", 20, "bold")).pack(anchor="w")
        tk.Label(titles, text="Windows 10 / 11  ·  " + core.system_arch().upper(), bg="#14283f", fg="#afc2da", font=("Microsoft YaHei UI", 10)).pack(anchor="w", pady=(4, 0))
        body = ttk.Frame(self.content, padding=(20, 10))
        body.pack(fill="both", expand=True)
        footer = ttk.Frame(body, padding=(0, 10, 0, 0))
        footer.pack(side="bottom", fill="x")
        self.tabs = ttk.Notebook(body)
        self.tabs.pack(fill="both", expand=True)
        self.local_tab = ttk.Frame(self.tabs, style="Card.TFrame", padding=16)
        remote = ttk.Frame(self.tabs, style="Card.TFrame", padding=16)
        self.tabs.add(self.local_tab, text=tr("安装 / 更新本地包"))
        self.tabs.add(remote, text=tr("在线下载并安装"))
        self._build_local(self.local_tab)
        self._build_remote(remote)
        statusrow = ttk.Frame(footer)
        statusrow.pack(fill="x")
        ttk.Label(statusrow, textvariable=self.status, font=("Microsoft YaHei UI", 10, "bold"), wraplength=730).pack(side="left", fill="x", expand=True)
        self.cancel_btn = ttk.Button(statusrow, text=tr("取消"), command=self.cancel, state="disabled")
        self.cancel_btn.pack(side="right")
        self.progress = ttk.Progressbar(footer, maximum=100)
        self.progress.pack(fill="x", pady=(7, 4))
        ttk.Label(footer, textvariable=self.detail_status, foreground=MUTED, font=("Microsoft YaHei UI", 9)).pack(anchor="w")
        logrow = ttk.Frame(footer)
        logrow.pack(fill="x", pady=(4, 0))
        ttk.Button(logrow, text=tr("查看日志"), command=self.show_log).pack(side="left")
        ttk.Button(logrow, text=tr("保存日志"), command=self.save_log).pack(side="left", padx=6)
        ttk.Button(logrow, text=tr("打开下载目录"), command=self.open_folder).pack(side="right")

    def _build_log(self):
        self.log_window = tk.Toplevel(self)
        self.log_window.withdraw()
        self.log_window.title(tr("运行日志 · {title}", title=app_title()))
        size_window(self.log_window, (900, 480), (500, 300))
        self.log_window.protocol("WM_DELETE_WINDOW", self.log_window.withdraw)
        self.log_view = scrolledtext.ScrolledText(self.log_window, state="disabled", wrap="word", padx=10, pady=10, font=("Microsoft YaHei UI", 9))
        self.log_view.pack(fill="both", expand=True)

    def about(self):
        dialog = tk.Toplevel(self)
        dialog.title(tr("关于"))
        dialog.transient(self)
        dialog.resizable(False, False)
        body = ttk.Frame(dialog, padding=20)
        body.pack(fill="both", expand=True)
        ttk.Label(body, text=app_title(), font=("Microsoft YaHei UI", 14, "bold")).pack(anchor="w")
        ttk.Label(body, text=tr("版权所有 © {year} {owner}", year=core.COPYRIGHT_YEAR,
                                owner=core.COPYRIGHT_OWNER)).pack(anchor="w", pady=(12, 4))
        ttk.Label(body, text=tr("保留所有权利。")).pack(anchor="w", pady=(0, 12))
        row = ttk.Frame(body)
        row.pack(fill="x")
        ttk.Button(row, text=tr("项目主页"), command=lambda: webbrowser.open(core.PROJECT_URL)).pack(side="left")
        ttk.Button(row, text=tr("关闭"), command=dialog.destroy).pack(side="right", padx=(12, 0))
        dialog.bind("<Escape>", lambda *_: dialog.destroy())
        dialog.grab_set()

    def change_language(self, code):
        if self.busy or code == get_language() or code not in LANGUAGES:
            self.language_choice.set(get_language())
            return
        try:
            save_language(code)
        except OSError as exc:
            self.language_choice.set(get_language())
            messagebox.showerror(tr("无法保存语言设置"), str(exc), parent=self)
            return
        tab = self.tabs.index(self.tabs.select())
        selected = self.selected_package()
        progress = self.progress["value"]
        set_language(code)
        self.title(app_title())
        self.log_window.title(tr("运行日志 · {title}", title=app_title()))
        self.menu.destroy()
        self.content.destroy()
        self.widgets.clear()
        self._build()
        self.tabs.select(tab)
        self.progress.configure(value=progress)
        self.extra_label.set(self.dependency_summary())
        if self.local_plan:
            self.show_plan(self.local_plan)
        elif self.main_path.get():
            self.invalidate_plan()
        else:
            self.plan_action.set(tr("等待选择安装包"))
        if self.result_context is not None or self.packages:
            self.render_packages()
            for key, package in self.rows.items():
                if package == selected:
                    self.tree.selection_set(key)
                    break
        self.status.set(tr("语言已切换。"))
        self.detail_status.set("")
        self.refresh_buttons()

    def _build_local(self, parent):
        ttk.Label(parent, text=tr("选择应用主包"), style="Card.TLabel", font=("Microsoft YaHei UI", 12, "bold")).pack(anchor="w")
        row = ttk.Frame(parent, style="Card.TFrame")
        row.pack(fill="x", pady=(10, 7))
        self.local_entry = ttk.Entry(row, textvariable=self.main_path)
        self.local_entry.pack(side="left", fill="x", expand=True)
        self.widgets.append(self.local_entry)
        self.pick_btn = self.button(row, tr("选择安装包…"), self.choose_main, primary=True, side="left", padx=(8, 0))
        ttk.Label(parent, text=tr("支持 .msix / .appx / .msixbundle / .appxbundle；更新时选择新版主包即可。"), style="Sub.TLabel").pack(anchor="w")
        versions = ttk.Frame(parent, style="Card.TFrame", padding=(0, 16, 0, 12))
        versions.pack(fill="x")
        for label, var in ((tr("当前已安装"), self.current_version), (tr("所选安装包"), self.target_version), (tr("检查结果"), self.plan_action)):
            col = ttk.Frame(versions, style="Card.TFrame")
            col.pack(side="left", fill="x", expand=True)
            ttk.Label(col, text=label, style="Sub.TLabel").pack(anchor="w")
            ttk.Label(col, textvariable=var, style="Card.TLabel", font=("Microsoft YaHei UI", 13, "bold")).pack(anchor="w", pady=(3, 0))
        bottom = ttk.Frame(parent, style="Card.TFrame")
        bottom.pack(side="bottom", fill="x")
        ttk.Label(bottom, textvariable=self.extra_label, style="Sub.TLabel", wraplength=800).pack(anchor="w", pady=(8, 5))
        row = ttk.Frame(bottom, style="Card.TFrame")
        row.pack(fill="x")
        self.add_files_btn = self.button(row, tr("补充依赖文件"), self.add_dependencies, side="left")
        self.add_folder_btn = self.button(row, tr("添加依赖目录"), self.add_dependency_folder, side="left", padx=6)
        self.clear_btn = self.button(row, tr("清空补充"), self.clear_dependencies, side="left")
        self.install_btn = self.button(row, tr("安装 / 更新"), self.install_local, primary=True, side="right")
        self.check_btn = self.button(row, tr("重新检查"), self.inspect_local, side="right", padx=8)
        self.force_local_box = ttk.Checkbutton(bottom, text=tr("安装时强制关闭目标应用及占用相关依赖的应用（请先保存工作）"), variable=self.force_shutdown)
        self.force_local_box.pack(anchor="w", pady=(8, 0))
        self.widgets.append(self.force_local_box)
        self.info = scrolledtext.ScrolledText(parent, height=8, wrap="word", bg="#f7f9fd", fg=INK, relief="flat", padx=12, pady=10, font=("Microsoft YaHei UI", 10), state="disabled")
        self.info.pack(fill="both", expand=True)
        self.set_info(tr("选择主安装包后，将显示应用身份、发布者、当前版本和目标版本。\n\n依赖包可与主包放在同一文件夹，程序会自动匹配；若放在其他位置，可使用下方的补充按钮。\n\n还没下载安装包？切换到“在线下载并安装”。"))

    def _build_remote(self, parent):
        ttk.Label(parent, text=tr("应用名称、商店链接或 Product ID"), style="Card.TLabel", font=("Microsoft YaHei UI", 12, "bold")).pack(anchor="w")
        row = ttk.Frame(parent, style="Card.TFrame")
        row.pack(fill="x", pady=8)
        self.entry = ttk.Entry(row, textvariable=self.input_url)
        self.entry.pack(side="left", fill="x", expand=True)
        self.widgets.append(self.entry)
        self.entry.bind("<Return>", self.resolve_app)
        self.resolve_btn = self.button(row, tr("搜索 / 解析"), self.resolve_app, primary=True, side="right", padx=(8, 0))
        self.web_search_btn = self.button(row, tr("网页搜索"), self.open_web_search, side="right", padx=(8, 0))
        row = ttk.Frame(parent, style="Card.TFrame")
        row.pack(fill="x", pady=(0, 7))
        ttk.Label(row, text=tr("目标架构"), style="Card.TLabel").pack(side="left")
        self.arch_box = ttk.Combobox(row, textvariable=self.arch, values=("x64", "arm64", "x86"), width=7, state="readonly")
        self.arch_box.pack(side="left", padx=6)
        self.ring_box = ttk.Combobox(row, textvariable=self.ring, values=("Retail", "RP"), width=8, state="readonly")
        self.ring_box.pack(side="left")
        ttk.Label(row, text=tr("Retail 正式版 / RP 预览版"), style="Sub.TLabel").pack(side="left", padx=8)
        self.package_count = ttk.Label(row, text=tr("尚未解析"), style="Sub.TLabel")
        self.package_count.pack(side="right")
        bottom = ttk.Frame(parent, style="Card.TFrame")
        bottom.pack(side="bottom", fill="x")
        row = ttk.Frame(bottom, style="Card.TFrame")
        row.pack(fill="x", pady=8)
        self.import_btn = self.button(row, tr("导入解析结果 HTML"), self.import_html, side="left")
        self.button(row, tr("浏览器打开解析站"), lambda: webbrowser.open(core.RESOLVER), side="left", padx=6)
        self.button(row, tr("导入方法"), self.import_help, side="left")
        self.direct_btn = self.button(row, tr("粘贴下载直链"), self.direct_links, side="right")
        row = ttk.Frame(bottom, style="Card.TFrame")
        row.pack(fill="x", pady=(0, 8))
        ttk.Label(row, text=tr("保存到"), style="Card.TLabel").pack(side="left", padx=(0, 6))
        self.folder_entry = ttk.Entry(row, textvariable=self.output_dir)
        self.folder_entry.pack(side="left", fill="x", expand=True)
        self.widgets.append(self.folder_entry)
        self.button(row, tr("选择目录"), self.choose_folder, side="left", padx=(6, 0))
        row = ttk.Frame(bottom, style="Card.TFrame")
        row.pack(fill="x")
        self.offline_install_btn = self.button(row, tr("下载并安装 / 更新"), lambda: self.download_selected(True), primary=True, side="right")
        self.download_btn = self.button(row, tr("仅下载"), lambda: self.download_selected(False), side="right", padx=8)
        self.route_btn = self.button(row, tr("下载路线…"), self.show_routes, side="left")
        self.route_mode = ttk.Label(row, style="Sub.TLabel")
        self.route_mode.pack(side="left", padx=8)
        self.force_online_box = ttk.Checkbutton(bottom, text=tr("安装时强制关闭目标应用及占用相关依赖的应用（请先保存工作）"), variable=self.force_shutdown)
        self.force_online_box.pack(anchor="w", pady=(8, 0))
        self.widgets.append(self.force_online_box)
        table = ttk.Frame(parent, style="Card.TFrame")
        table.pack(fill="both", expand=True)
        self.tree = ttk.Treeview(table, columns=("file", "version", "arch", "size"), show="headings", selectmode="browse", height=5)
        for key, name, width in (("file", tr("安装包"), 480), ("version", tr("版本"), 140), ("arch", tr("架构"), 70), ("size", tr("大小"), 90)):
            self.tree.heading(key, text=name)
            self.tree.column(key, width=width, minwidth=50, stretch=key == "file")
        self.tree.pack(side="left", fill="both", expand=True)
        scrollbar = ttk.Scrollbar(table, orient="vertical", command=self.tree.yview)
        scrollbar.pack(side="right", fill="y")
        self.tree.configure(yscrollcommand=scrollbar.set)
        self.tree.tag_configure("framework", foreground=MUTED)
        self.tree.bind("<<TreeviewSelect>>", lambda *_: self.refresh_buttons())

    def set_info(self, text):
        self.info.configure(state="normal")
        self.info.delete("1.0", "end")
        self.info.insert("end", text)
        self.info.configure(state="disabled")

    def invalidate_plan(self, *_):
        self.local_plan = None
        self.current_version.set("—")
        self.target_version.set("—")
        self.plan_action.set(tr("需要检查"))
        self.set_info(tr("文件或依赖选择已变化，等待重新检查。"))
        self.refresh_buttons()

    def choose_main(self):
        path = filedialog.askopenfilename(parent=self, title=tr("选择要安装或更新的主包"), filetypes=package_types())
        if path:
            self.extra_paths = []
            self.extra_label.set(tr("自动检查主包所在目录；本机已有的依赖会自动识别。"))
            self.main_path.set(path)
            self.inspect_local()

    def add_dependencies(self):
        paths = filedialog.askopenfilenames(parent=self, title=tr("选择依赖包"), filetypes=package_types())
        if paths:
            self.extra_paths = list(dict.fromkeys(self.extra_paths + list(paths)))
            self.dependencies_changed()

    def add_dependency_folder(self):
        path = filedialog.askdirectory(parent=self, title=tr("选择依赖包所在目录（只扫描这一层）"))
        if path:
            self.extra_paths = list(dict.fromkeys(self.extra_paths + [path]))
            self.dependencies_changed()

    def clear_dependencies(self):
        self.extra_paths = []
        self.dependencies_changed()

    def dependency_summary(self):
        if self.extra_paths:
            return tr("已补充 {count} 个依赖文件或目录；同时检查主包所在目录。", count=len(self.extra_paths))
        return tr("自动检查主包所在目录；本机已有的依赖会自动识别。")

    def dependencies_changed(self):
        self.extra_label.set(self.dependency_summary())
        self.invalidate_plan()
        if self.main_path.get().strip():
            self.inspect_local()

    def inspect_local(self):
        path, extras = self.main_path.get().strip().strip('"'), tuple(self.extra_paths)
        if not path:
            return
        self.invalidate_plan()
        def task():
            plan = local_ops.analyze(path, extras, cancel=self.cancel_event, emit=self.emit)
            self.emit("plan", plan)
            return tr("检查完成 · {action}", action=tr("请补充依赖或处理提示" if plan.issues else plan.action))
        self.start(tr("正在读取安装包、对比版本与检查依赖…"), task, cancellable=True)

    def install_local(self):
        plan = self.local_plan
        if not plan or not plan.ready:
            return
        force_shutdown = self.confirm_shutdown(plan.manifest.name)
        if force_shutdown is None:
            return
        extras = tuple(self.extra_paths)
        def task():
            result = local_ops.execute(plan, self.emit, force_shutdown=force_shutdown)
            try:
                self.emit("plan", local_ops.analyze(plan.main, extras, emit=self.emit))
            except Exception as exc:
                self.emit("log", tr("安装已验证，但刷新版本信息失败：{error}", error=exc))
            return result
        self.start(tr("正在准备安装 / 更新…"), task)

    def confirm_shutdown(self, target):
        enabled = bool(self.force_shutdown.get())
        if enabled and not messagebox.askyesno(
            tr("强制关闭并安装 / 更新"), tr("目标应用：{target}\n\nWindows 将在部署时强制关闭目标应用，以及使用相关依赖的应用。未保存的内容可能丢失。\n\n如果更新 Codex，当前 Codex 窗口也可能关闭。请先保存工作。\n\n是否继续？", target=target),
            parent=self, icon="warning", default="no"
        ):
            return None
        return enabled

    def input_changed(self, *_):
        self.packages, self.result_context = [], None
        self.render_packages()

    def channel_changed(self, *_):
        if self.result_context and self.result_context[0] != "import":
            self.input_changed()

    def selected_package(self):
        selection = self.tree.selection()
        return self.rows.get(selection[0]) if selection else None

    def render_packages(self):
        self.tree.delete(*self.tree.get_children())
        self.rows.clear()
        arch = self.arch.get()
        packages = [p for p in self.packages if p.bundle or (p.arch in (arch, "neutral") and not p.resource)]
        best = core.recommended(packages, arch)
        for i, package in enumerate(packages):
            key = str(i)
            self.rows[key] = package
            self.tree.insert("", "end", iid=key, values=(package.filename, package.version, package.arch, package.size or "—"), tags=("framework",) if package.framework_hint else ())
            if package == best:
                self.tree.selection_set(key)
        self.package_count.configure(text=tr("{count} 个适配文件", count=len(packages)))
        self.refresh_buttons()

    def resolve_app(self, event=None):
        if self.busy:
            return "break"
        value = self.input_url.get().strip()
        if not value:
            messagebox.showerror(tr("请输入应用名称"), tr("例如：微信、ChatGPT、便签；也可以粘贴商店链接。"), parent=self)
            return "break"
        # Names such as VisualStudio are 12 letters too; raw IDs normally contain digits.
        looks_like_link = "://" in value or value.lower().startswith(("www.", "apps.microsoft.com/", "apps.windows.com/", "microsoft.com/"))
        looks_like_id = bool(re.fullmatch(r"[A-Za-z0-9]{12}", value)) and (any(c.isdigit() for c in value) or value.upper().startswith("XP"))
        if not looks_like_link and not looks_like_id:
            self.search_name(value)
            return "break"
        try:
            pid = core.product_id(value)
        except core.AppError as exc:
            messagebox.showerror(tr("检查应用地址"), str(exc), parent=self)
            return
        ring = self.ring.get()
        self.packages = []
        self.render_packages()
        def task():
            packages = core.resolve(pid, ring, self.cancel_event)
            self.emit("packages", (packages, (pid, ring)))
            return tr("解析完成 · 请选择主安装包")
        self.start(tr("正在解析安装包链接…"), task, cancellable=True)
        return "break"

    def search_name(self, query):
        self.packages, self.result_context = [], None
        self.render_packages()
        def task():
            results = store_search.search_apps(query, self.cancel_event)
            if self.cancel_event.is_set():
                raise core.Cancelled(tr("搜索已取消。"))
            self.emit("search_results", (query, results))
            return tr("搜索完成 · {count} 个结果，请核对名称和发布者", count=len(results))
        self.start(tr("正在按名称搜索微软商店…"), task, cancellable=True)

    def open_web_search(self):
        try:
            webbrowser.open(store_search.browser_search_url(self.input_url.get()))
        except core.AppError as exc:
            messagebox.showerror(tr("检查搜索名称"), str(exc), parent=self)

    def choose_search_result(self, item):
        if self.busy or not item.supports_package_download:
            return
        self.log(tr("已选择搜索结果：{name} / {publisher} / {product_id}", name=item.name, publisher=item.publisher or tr("未提供发布者"), product_id=item.product_id))
        self.input_url.set(item.url)
        self.resolve_app()

    def import_html(self):
        path = filedialog.askopenfilename(parent=self, title=tr("导入解析结果"), filetypes=[(tr("HTML 文件"), "*.html *.htm")])
        if not path:
            return
        try:
            if Path(path).stat().st_size > 8 * 1024 * 1024:
                raise core.AppError(tr("HTML 文件超过 8 MB。"))
            self.packages = core.parse_packages(Path(path).read_text(encoding="utf-8-sig", errors="replace"))
            self.result_context = ("import", path)
            self.render_packages()
            self.log(tr("已导入解析结果，请核对选中主包。导入内容不与输入的商店 ID 自动绑定。"))
            self.status.set(tr("导入完成 · 请核对所选主包名称"))
        except Exception as exc:
            messagebox.showerror(tr("导入失败"), str(exc), parent=self)

    def import_help(self):
        messagebox.showinfo(tr("导入方法"), tr("1. 打开解析站，粘贴应用商店链接，选择 Retail 并解析。\n2. 若出现浏览器验证，请自行完成。\n3. 结果表出现后，按 Ctrl+S 保存为“网页，仅 HTML”。\n4. 回到程序，点击“导入解析结果 HTML”。\n\n若保存文件不含结果表，可通过浏览器开发者工具复制结果表 HTML 到 UTF-8 文件后导入。下载链接过期时需要重新解析。\n\n已下载的主包和依赖可直接在“安装 / 更新本地包”中使用。"), parent=self)

    @staticmethod
    def route_key(package):
        return (package.filename.casefold(), package.sha1.lower() or package.url)

    def show_routes(self):
        package = self.selected_package()
        if self.busy or not package or not package.application_candidate:
            return

        def task():
            routes = core.available_routes(package, self.cancel_event, test=True)
            self.emit("route_results", (package, routes))
            return tr("下载路线已就绪")

        self.start(tr("正在查找可用下载路线…"), task, cancellable=True)

    def show_route_choices(self, package, routes):
        selected = self.selected_package()
        if not selected or self.route_key(selected) != self.route_key(package):
            return
        if self.route_dialog is not None and self.route_dialog.winfo_exists():
            self.route_dialog.destroy()
        key = self.route_key(package)
        self.route_dialog = RouteChoiceDialog(self, package.filename, routes, self.route_choices.get(key),
                                             lambda choice: self.apply_route(key, choice), self.show_routes)

    def apply_route(self, key, choice):
        selected = self.selected_package()
        if self.busy or not selected or self.route_key(selected) != key:
            return
        if choice is None:
            self.route_choices.pop(key, None)
            self.status.set(tr("已切回自动选路。"))
        else:
            self.route_choices[key] = choice
            self.status.set(tr("已选手动路线 · {route}", route=choice.label))
        self.refresh_buttons()

    def download_selected(self, install):
        package = self.selected_package()
        if not package or not package.application_candidate:
            return
        target, arch, packages = self.output_dir.get().strip(), self.arch.get(), list(self.packages)
        if not target or not Path(target).is_absolute():
            messagebox.showerror(tr("检查保存目录"), tr("请选择有效的绝对路径。"), parent=self)
            return
        force_shutdown = self.confirm_shutdown(package.name) if install else False
        if force_shutdown is None:
            return
        choice = self.route_choices.get(self.route_key(package))
        max_connections = self.download_connections.get()
        context = self.result_context
        refresh = None
        if context is not None and context[0] != "import":
            product, channel = context

            def refresh():
                return core.resolve(product, channel, self.cancel_event)

        def task():
            folders = []
            def forward(kind, data):
                if kind == "folder":
                    folders.append(data)
                self.emit(kind, data)
            installed = local_ops.inventory() if install else None
            result = core.offline_workflow(package, packages, target, arch, False, self.cancel_event, forward,
                                           installed=installed, refresh=refresh,
                                           route_choice=choice.id if choice else None,
                                           max_connections=max_connections)
            if install:
                plan = local_ops.analyze(Path(folders[-1]) / package.filename, installed=installed, cancel=self.cancel_event, emit=self.emit)
                self.emit("plan", plan)
                core.check_cancel(self.cancel_event)
                if plan.issues:
                    raise core.AppError(tr("安装前检查未通过：\n{issues}", issues="\n".join(plan.issues)))
                if not plan.ready:
                    return tr("{action}，无需安装。", action=tr(plan.action))
                result = local_ops.execute(plan, self.emit, force_shutdown=force_shutdown)
                try:
                    self.emit("plan", local_ops.analyze(plan.main, emit=self.emit))
                except Exception as exc:
                    self.emit("log", tr("安装已验证，但刷新版本信息失败：{error}", error=exc))
            return result
        self.start(tr("正在下载主包并检查依赖…"), task, cancellable=True)

    def direct_links(self):
        dialog = tk.Toplevel(self)
        dialog.title(tr("粘贴微软下载直链"))
        size_window(dialog, (780, 420), (740, 380))
        dialog.transient(self)
        ttk.Label(dialog, text=tr("从解析结果复制主包和依赖的下载地址，每行一个。"), padding=12).pack(anchor="w")
        entry = scrolledtext.ScrolledText(dialog, wrap="word", height=9, font=("Microsoft YaHei UI", 10))
        entry.pack(fill="both", expand=True, padx=12)
        ttk.Label(dialog, text=tr("接受微软 HTTPS 下载直链。HTTP 分发链接请用在线解析或导入 HTML，以便同时取得校验值。"), wraplength=730, padding=12).pack(anchor="w")
        def submit():
            text = entry.get("1.0", "end").strip()
            target = self.output_dir.get().strip()
            if not text or not target or not Path(target).is_absolute():
                messagebox.showerror(tr("检查输入"), tr("请填写下载链接，并在主界面选择有效保存目录。"), parent=dialog)
                return
            max_connections = self.download_connections.get()
            dialog.destroy()
            def task():
                path = remote_ops.direct_downloads(text, target, self.cancel_event, self.emit,
                                                  max_connections=max_connections)
                plan = local_ops.analyze(path, cancel=self.cancel_event, emit=self.emit)
                self.emit("plan", plan)
                return tr("直链下载完成 · {action}", action=tr("请处理依赖提示" if plan.issues else "检查结果已显示，可安装或更新"))
            self.start(tr("正在下载直链安装包…"), task, cancellable=True)
        ttk.Button(dialog, text=tr("下载并检查"), command=submit, style="Primary.TButton").pack(anchor="e", padx=12, pady=12)
        dialog.grab_set()
        entry.focus_set()

    def refresh_buttons(self):
        if not hasattr(self, "install_btn") or not hasattr(self, "offline_install_btn"):
            return
        for widget in self.widgets:
            widget.configure(state="disabled" if self.busy else "normal")
        self.menu.entryconfigure(0, state="disabled" if self.busy else "normal")
        self.menu.entryconfigure(self.download_menu_index, state="disabled" if self.busy else "normal")
        self.arch_box.configure(state="disabled" if self.busy else "readonly")
        self.ring_box.configure(state="disabled" if self.busy else "readonly")
        ready = bool(self.local_plan and self.local_plan.ready)
        self.install_btn.configure(state="normal" if ready and not self.busy else "disabled",
                                   text=tr("{action}此应用", action=tr(self.local_plan.action)) if ready else tr("安装 / 更新"))
        self.check_btn.configure(state="normal" if self.main_path.get().strip() and not self.busy else "disabled")
        selected = self.selected_package()
        available = not self.busy and selected is not None and selected.application_candidate
        self.route_btn.configure(state="normal" if available else "disabled")
        if selected and selected.application_candidate:
            manual = self.route_key(selected) in self.route_choices
            self.route_mode.configure(text=tr("手动" if manual else "自动"))
        else:
            self.route_mode.configure(text="")
        self.download_btn.configure(state="normal" if available else "disabled")
        self.offline_install_btn.configure(state="normal" if available and self.arch.get() == core.system_arch() else "disabled")
        self.cancel_btn.configure(state="normal" if self.busy and self.cancellable and not self.installing else "disabled")

    def emit(self, kind, data):
        self.events.put((kind, data))

    def show_plan(self, plan):
        self.current_version.set(tr(plan.current))
        self.target_version.set(plan.manifest.version)
        self.plan_action.set(tr("需要处理提示" if plan.issues else plan.action))
        self.set_info(local_ops.describe(plan))

    def start(self, label, function, cancellable=False):
        if self.busy:
            return
        self.busy, self.installing, self.cancellable = True, False, cancellable
        self.pending_search_results = None
        self.pending_route_results = None
        self.cancel_event.clear()
        self.status.set(label)
        self.detail_status.set("")
        self.progress.configure(mode="indeterminate")
        self.progress.start(12)
        self.refresh_buttons()
        def worker():
            try:
                self.emit("done", function() or tr("任务完成。"))
            except core.Cancelled as exc:
                self.emit("cancelled", str(exc))
            except Exception as exc:
                self.emit("error", str(exc) or type(exc).__name__)
        threading.Thread(target=worker, daemon=False).start()

    def drain(self):
        for _ in range(100):
            try:
                kind, data = self.events.get_nowait()
            except queue.Empty:
                break
            if kind == "log":
                self.log(data)
            elif kind == "plan":
                if str(data.main) != self.main_path.get():
                    old_main = Path(self.main_path.get()).resolve() if self.main_path.get() else None
                    self.main_path.set(str(data.main))
                    if old_main != data.main:
                        self.extra_paths = []
                        self.extra_label.set(tr("自动检查主包所在目录；本机已有的依赖会自动识别。"))
                self.local_plan = data
                self.show_plan(data)
                self.tabs.select(self.local_tab)
                self.refresh_buttons()
            elif kind == "packages":
                self.packages, self.result_context = data
                self.render_packages()
            elif kind == "search_results":
                self.pending_search_results = data
            elif kind == "route_results":
                self.pending_route_results = data
            elif kind == "folder":
                self.latest_folder = data
                self.log(tr("本次文件目录：{path}", path=data))
            elif kind == "installing":
                self.installing = True
                self.status.set(data)
                self.log(data)
                self.detail_status.set(tr("部署中，请等待完成。若提示应用正在运行，退出该应用后重试。"))
                self.progress.stop()
                self.progress.configure(mode="indeterminate")
                self.progress.start(12)
                self.refresh_buttons()
            elif kind == "progress":
                name, done, total = data
                if total:
                    self.progress.stop()
                    self.progress.configure(mode="determinate", value=done * 100 / total)
                self.detail_status.set(f"{name[:58]}   {core.human_bytes(done)}" + (f" / {core.human_bytes(total)}" if total else ""))
            elif kind == "download_status":
                self.detail_status.set(data)
            elif kind in ("done", "error", "cancelled"):
                self.busy = self.installing = False
                self.progress.stop()
                self.progress.configure(mode="determinate", value=100 if kind == "done" else 0)
                self.status.set(str(data).splitlines()[0][:85])
                self.detail_status.set("")
                self.log(data)
                self.refresh_buttons()
                pending = self.pending_search_results
                self.pending_search_results = None
                route_results = self.pending_route_results
                self.pending_route_results = None
                if kind == "done" and not self.cancel_event.is_set():
                    if pending is not None:
                        query, results = pending
                        if self.search_dialog is not None and self.search_dialog.winfo_exists():
                            self.search_dialog.destroy()
                        self.search_dialog = SearchResultsDialog(self, query, results, self.choose_search_result)
                    if route_results is not None:
                        self.show_route_choices(*route_results)
                if kind == "error":
                    details = str(data)[:2200]
                    if self.session_log.path and not self.session_log.error:
                        details += tr("\n\n日志已保存：\n{path}", path=self.session_log.path)
                    messagebox.showerror(tr("任务未完成"), details, parent=self)
        self._after_id = self.after(100, self.drain)

    def log(self, text):
        for line in str(text).splitlines():
            if not line.strip():
                continue
            value = f"[{time.strftime('%H:%M:%S')}] {line}"
            self.log_lines.append(value)
            self.session_log.append(value)
            self.log_view.configure(state="normal")
            self.log_view.insert("end", value + "\n")
            self.log_view.see("end")
            self.log_view.configure(state="disabled")
        if len(self.log_lines) > 6000:
            self.log_lines = self.log_lines[-5000:]
            self.log_view.configure(state="normal")
            self.log_view.delete("1.0", "1001.0")
            self.log_view.configure(state="disabled")

    def choose_folder(self):
        path = filedialog.askdirectory(parent=self, title=tr("选择下载目录"))
        if path:
            self.output_dir.set(path)

    def open_folder(self):
        path = Path(self.latest_folder or self.output_dir.get())
        try:
            path.mkdir(parents=True, exist_ok=True)
            os.startfile(str(path))
        except OSError as exc:
            messagebox.showerror(tr("无法打开目录"), str(exc), parent=self)

    def show_log(self):
        self.log_window.deiconify()
        self.log_window.lift()

    def save_log(self):
        path = filedialog.asksaveasfilename(parent=self, title=tr("保存日志"), defaultextension=".txt", initialfile="StoreAppHelper-log.txt")
        if path:
            try:
                Path(path).write_text("\n".join(self.log_lines), encoding="utf-8-sig")
            except OSError as exc:
                messagebox.showerror(tr("保存失败"), str(exc), parent=self)

    def cancel(self):
        if self.cancellable and not self.installing:
            self.cancel_event.set()
            self.cancel_btn.configure(state="disabled")
            self.status.set(tr("正在取消，等待当前读取结束…"))

    def close(self):
        if self.busy:
            messagebox.showinfo(tr("任务正在进行"), tr("请等待任务结束。下载和检查阶段可以取消，已开始的系统部署需要等待完成。"), parent=self)
            return
        self.destroy()

    def destroy(self):
        if hasattr(self, "_after_id"):
            self.after_cancel(self._after_id)
        super().destroy()


def main():
    if os.name != "nt":
        raise SystemExit("This app requires Windows.")
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(1)
    except (AttributeError, OSError):
        pass
    load_language()
    ui = App()
    if len(sys.argv) > 1:
        ui.main_path.set(sys.argv[1])
        ui.extra_paths = sys.argv[2:]
        ui.after(250, ui.inspect_local)
    ui.mainloop()


if __name__ == "__main__":
    main()
