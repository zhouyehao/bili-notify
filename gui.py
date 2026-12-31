# -*- coding: utf-8 -*-
"""图形界面（tkinter / 标准库）：把 BiliNotify 变成可鼠标点击操作的桌面程序。

只用标准库 tkinter，不引入任何第三方依赖；打包进单文件 exe 后双击即可出现窗口。
界面直接操作同进程内的 App（Monitor + LLBotManager + 控制 API），不经过网络。
"""
import logging
import os
import queue
import sys
import threading
import time
import urllib.parse
import webbrowser
import tkinter as tk
from tkinter import messagebox, ttk

from logutil import setup_logging
from paths import APP_NAME, BASE_DIR, BUNDLE_DIR, LOG_DIR, VERSION
from tray import TrayIcon

LOG = logging.getLogger("gui")
FONT = "Microsoft YaHei UI"
COL = {
    "bg": "#eef2f7", "card": "#ffffff", "border": "#dbe3ee", "text": "#1f2937",
    "muted": "#7b8794", "blue": "#00a1d6", "blue_dark": "#0284c7", "green": "#16a34a",
    "red": "#e5484d", "amber": "#d97706", "orange": "#f97316", "row": "#f8fafc", "chip": "#e0f2fe",
}


def _f(size=10, bold=False):
    return (FONT, size, "bold" if bold else "normal")


def _icon_path():
    """应用图标（打包后在 _MEIPASS/assets，源码运行在项目 assets/）。"""
    for base in (BUNDLE_DIR, BASE_DIR):
        p = os.path.join(base, "assets", "app.ico")
        if os.path.exists(p):
            return p
    return ""


def enable_dpi_awareness():
    """让 Windows 按原生分辨率渲染界面（125%/150% 缩放时文字不再被拉伸发虚）。"""
    if os.name != "nt":
        return
    try:
        import ctypes
        try:
            ctypes.windll.shcore.SetProcessDpiAwareness(1)  # PROCESS_SYSTEM_DPI_AWARE
        except Exception:  # noqa: BLE001
            ctypes.windll.user32.SetProcessDPIAware()
    except Exception:  # noqa: BLE001
        pass


def hide_own_console():
    """双击 exe 启动 GUI 时，隐藏属于本进程自己的黑色控制台窗口。"""
    if os.name != "nt" or not getattr(sys, "frozen", False):
        return
    try:
        import ctypes
        k32 = ctypes.windll.kernel32
        hwnd = k32.GetConsoleWindow()
        if not hwnd:
            return
        arr = (ctypes.c_uint * 8)()
        n = k32.GetConsoleProcessList(arr, 8)
        if n <= 1:  # 控制台只属于本进程（双击启动），不是从终端里运行的
            ctypes.windll.user32.ShowWindow(hwnd, 0)
    except Exception:  # noqa: BLE001
        pass


class GuiShell:
    def __init__(self, root, app):
        self.root = root
        self.app = app
        self._snapshot = {}
        self._snap_lock = threading.Lock()
        self._stop = threading.Event()
        self._closing = False
        self._live_widgets = {}
        self._drag = None
        self._msg_after = None
        self._tray = None
        self._tray_q = queue.Queue()
        self._tray_notified = False
        self._build_style()
        self._build_ui()
        self._load_config_to_ui()
        self._start_status_poller()
        self._init_tray()
        self._tick()
        self._poll_tray()

    # ------------------------------------------------------------------ 托盘
    def _init_tray(self):
        """右下角托盘图标：左键恢复窗口，右键「显示主窗口 / 退出程序」。创建失败时退回旧的关闭询问框。"""
        try:
            self._tray = TrayIcon(
                _icon_path(), APP_NAME,
                on_show=lambda: self._tray_q.put("show"),
                on_quit=lambda: self._tray_q.put("quit"),
            )
            if not self._tray.start():
                LOG.warning("托盘图标创建失败: %s", getattr(self._tray, "error", ""))
                self._tray = None
            else:
                LOG.info("托盘图标已创建")
        except Exception:  # noqa: BLE001
            LOG.exception("托盘图标创建异常")
            self._tray = None

    def _poll_tray(self):
        """主线程轮询托盘线程发来的动作（Tk 不是线程安全的，所有 UI 操作都在主线程做）。"""
        if self._closing:
            return
        try:
            while True:
                act = self._tray_q.get_nowait()
                if act == "show":
                    self.show_window()
                elif act == "quit":
                    self.quit_app()
                    return
        except queue.Empty:
            pass
        try:
            self.root.after(150, self._poll_tray)
        except tk.TclError:
            pass

    def show_window(self):
        try:
            self.root.deiconify()
            self.root.state("normal")
            self.root.lift()
            self.root.focus_force()
        except tk.TclError:
            pass

    def hide_to_tray(self):
        """点 X：只隐藏窗口到右下角托盘，监控继续在后台跑。"""
        try:
            self.root.withdraw()
        except tk.TclError:
            return
        self.set_msg("已最小化到托盘，后台继续监控（右键托盘图标 → 退出程序）")
        if self._tray and not self._tray_notified:
            self._tray_notified = True
            self._tray.notify(APP_NAME, "仍在后台监控。\n右键右下角托盘图标 → 退出程序。")

    # ------------------------------------------------------------------ 样式
    def _build_style(self):
        st = ttk.Style(self.root)
        try:
            st.theme_use("clam")
        except tk.TclError:
            pass
        st.configure("TNotebook", background=COL["bg"], borderwidth=0, tabmargins=(0, 4, 0, 0))
        st.configure("TNotebook.Tab", padding=(14, 7), font=_f(10), background="#e2e8f0",
                     foreground=COL["muted"], borderwidth=0)
        st.map("TNotebook.Tab", background=[("selected", COL["card"])],
               foreground=[("selected", COL["blue_dark"])])
        st.configure("Vertical.TScrollbar", background="#cbd5e1", troughcolor=COL["bg"],
                     borderwidth=0, arrowsize=12)

    # ------------------------------------------------------------------ 构建界面
    def _build_ui(self):
        r = self.root
        r.title(APP_NAME)
        try:
            ico = _icon_path()
            if ico:
                r.iconbitmap(default=ico)
        except Exception:  # noqa: BLE001
            pass
        r.geometry("1200x890")
        r.minsize(1000, 720)
        r.configure(bg=COL["bg"])

        # ---------- 顶栏 ----------
        top = tk.Frame(r, bg=COL["card"], highlightbackground=COL["border"], highlightthickness=1)
        top.pack(fill="x", padx=12, pady=(12, 8))
        left = tk.Frame(top, bg=COL["card"])
        left.pack(side="left", padx=14, pady=10)
        tk.Label(left, text=APP_NAME, font=_f(16, True), fg=COL["text"],
                 bg=COL["card"]).pack(anchor="w")

        right = tk.Frame(top, bg=COL["card"])
        right.pack(side="right", padx=12, pady=10)
        self._btn(right, "cos监控老大爷", self.act_open_multiview, "#f97316", width=13).pack(
            side="left", padx=(0, 10))
        self.pill_run = tk.Label(right, text="● 监控中", font=_f(10, True), fg=COL["green"],
                                 bg="#dcfce7", padx=10, pady=4)
        self.pill_run.pack(side="left", padx=4)
        self.pill_qq = tk.Label(right, text="● QQ 未连接", font=_f(10, True), fg=COL["muted"],
                                bg="#e2e8f0", padx=10, pady=4)
        self.pill_qq.pack(side="left", padx=4)
        self.btn_pause = self._btn(right, "暂停监控", self.act_toggle_pause, COL["amber"], width=9)
        self.btn_pause.pack(side="left", padx=4)
        self._btn(right, "立即检测", self.act_poll, COL["blue_dark"], width=9).pack(side="left", padx=4)
        self._btn(right, "测试推送", self.act_test_push, COL["blue"], width=9).pack(side="left", padx=4)
        self._btn(right, "重置基线", self.act_reset, "#64748b", width=9).pack(side="left", padx=4)

        body = tk.Frame(r, bg=COL["bg"])
        body.pack(fill="both", expand=True, padx=12, pady=(0, 6))
        body.grid_columnconfigure(0, weight=1)
        body.grid_rowconfigure(0, weight=1)

        # ---------- 左列 ----------
        lcol = tk.Frame(body, bg=COL["bg"])
        lcol.grid(row=0, column=0, sticky="nsew", padx=(0, 10))
        lcol.grid_columnconfigure(0, weight=1)

        self._build_live_cards(lcol)
        self._build_content_card(lcol)
        self._build_targets_card(lcol)

        # ---------- 右列 Notebook ----------
        self.nb = ttk.Notebook(body, width=430)
        self.nb.grid(row=0, column=1, sticky="nsew")
        self._sidebar_collapsed = False
        rail = tk.Frame(body, bg=COL["bg"])
        rail.grid(row=0, column=2, sticky="ns")
        self.btn_drawer = tk.Button(
            rail, text="»\n收起", command=self.act_toggle_sidebar, font=_f(9),
            bg="#e2e8f0", fg=COL["text"], activebackground="#cbd5e1", relief="flat",
            bd=0, width=3, padx=2, pady=10, cursor="hand2", highlightthickness=0)
        self.btn_drawer.pack(side="top", pady=14)

        self.tab_overview = tk.Frame(self.nb, bg=COL["card"])
        self.tab_freq = tk.Frame(self.nb, bg=COL["card"])
        self.tab_qq = tk.Frame(self.nb, bg=COL["card"])
        self.tab_logs = tk.Frame(self.nb, bg=COL["card"])
        self.tab_ai = tk.Frame(self.nb, bg=COL["card"])
        self.nb.add(self.tab_overview, text="概览")
        self.nb.add(self.tab_freq, text="频率/开关")
        self.nb.add(self.tab_qq, text="QQ 协议端")
        self.nb.add(self.tab_logs, text="日志")
        self.nb.add(self.tab_ai, text="AI 接口")
        self._build_overview(self.tab_overview)
        self._build_freq(self.tab_freq)
        self._build_qq(self.tab_qq)
        self._build_logs(self.tab_logs)
        self._build_ai(self.tab_ai)

        # ---------- 底栏 ----------
        bar = tk.Frame(r, bg=COL["card"], highlightbackground=COL["border"], highlightthickness=1)
        bar.pack(fill="x", padx=12, pady=(0, 10))
        self.lbl_msg = tk.Label(bar, text="就绪", font=_f(9), fg=COL["muted"], bg=COL["card"])
        self.lbl_msg.pack(side="left", padx=12, pady=6)
        self.lbl_refresh = tk.Label(bar, text="v%s · 等待刷新" % VERSION, font=_f(9), fg=COL["muted"], bg=COL["card"])
        self.lbl_refresh.pack(side="right", padx=12, pady=6)

    def _card(self, parent, title, expand=False):
        wrap = tk.Frame(parent, bg=COL["card"], highlightbackground=COL["border"], highlightthickness=1)
        wrap.pack(fill="x" if not expand else "both", expand=expand, pady=(0, 10))
        tk.Label(wrap, text=title, font=_f(10, True), fg=COL["blue_dark"], bg=COL["card"],
                 anchor="w").pack(fill="x", padx=12, pady=(8, 2))
        inner = tk.Frame(wrap, bg=COL["card"])
        inner.pack(fill="both", expand=True, padx=12, pady=(0, 10))
        return inner

    def _btn(self, parent, text, cmd, bg, fg="white", width=None, small=False):
        b = tk.Button(parent, text=text, command=cmd, bg=bg, fg=fg, activebackground=bg,
                      activeforeground=fg, relief="flat", cursor="hand2",
                      font=_f(9 if small else 10, not small), padx=8, pady=3 if small else 5,
                      highlightthickness=0, bd=0)
        if width:
            b.configure(width=width)
        return b

    # ------------------------------------------------------------------ 左列：直播卡片
    LIVE_COLS = 3
    LIVE_MAX_H = 348

    def _build_live_cards(self, parent):
        wrap = tk.Frame(parent, bg=COL["card"], highlightbackground=COL["border"], highlightthickness=1)
        wrap.pack(fill="x", pady=(0, 10))
        head = tk.Frame(wrap, bg=COL["card"])
        head.pack(fill="x", padx=12, pady=(8, 2))
        tk.Label(head, text="直播状态", font=_f(10, True),
                 fg=COL["blue_dark"], bg=COL["card"]).pack(side="left")
        self.lbl_user_count = tk.Label(head, text="", font=_f(9), fg=COL["muted"], bg=COL["card"])
        self.lbl_user_count.pack(side="left", padx=8)
        self._btn(head, "＋ 添加 UP 主", self.act_open_add_user, COL["blue_dark"], small=True).pack(
            side="right")

        holder = tk.Frame(wrap, bg=COL["card"])
        holder.pack(fill="x", padx=8, pady=(0, 8))
        self.live_canvas = tk.Canvas(holder, bg=COL["card"], highlightthickness=0, height=140,
                                     yscrollincrement=24)
        sb = ttk.Scrollbar(holder, orient="vertical", command=self.live_canvas.yview)
        self.live_canvas.configure(yscrollcommand=sb.set)
        sb.pack(side="right", fill="y")
        self.live_canvas.pack(side="left", fill="x", expand=True)
        self.live_inner = tk.Frame(self.live_canvas, bg=COL["card"])
        self.live_window = self.live_canvas.create_window(0, 0, window=self.live_inner, anchor="nw")
        self.live_canvas.bind("<Configure>", self._on_live_canvas_configure)
        for i in range(self.LIVE_COLS):
            self.live_inner.grid_columnconfigure(i, weight=1, uniform="live")
        self._live_widgets = {}
        self._rebuild_live_cards()

    def _on_live_canvas_configure(self, event):
        try:
            self.live_canvas.itemconfigure(self.live_window, width=event.width)
        except tk.TclError:
            pass

    def _on_live_mousewheel(self, event):
        try:
            self.live_canvas.yview_scroll(int(-1 * (event.delta / 120)), "units")
        except tk.TclError:
            pass

    def _bind_live_wheel(self, widget):
        widget.bind("<MouseWheel>", self._on_live_mousewheel)
        for child in widget.winfo_children():
            self._bind_live_wheel(child)

    def _rebuild_live_cards(self):
        """按当前配置重建全部直播卡片（一个 UP 一张卡；3 列自动换行，超出滚动）。"""
        for w in list(self._live_widgets.values()):
            try:
                w["box"].destroy()
            except tk.TclError:
                pass
        self._live_widgets = {}
        users = (self.app.cfg.get("bilibili") or {}).get("users") or []
        for i, u in enumerate(users):
            row, col = divmod(i, self.LIVE_COLS)
            box = tk.Frame(self.live_inner, bg=COL["row"], highlightbackground=COL["border"],
                           highlightthickness=1)
            box.grid(row=row, column=col, sticky="nsew", padx=4, pady=4)
            hd = tk.Frame(box, bg=COL["row"])
            hd.pack(fill="x", padx=8, pady=(6, 0))
            dot = tk.Label(hd, text="●", font=_f(12), fg=COL["muted"], bg=COL["row"])
            dot.pack(side="left")
            tk.Label(hd, text=u.get("name") or str(u.get("mid")), font=_f(10, True), fg=COL["text"],
                     bg=COL["row"], anchor="w", justify="left", wraplength=165).pack(
                side="left", padx=4)
            state = tk.Label(box, text="未开播", font=_f(9, True), fg=COL["muted"], bg=COL["row"],
                             anchor="w")
            state.pack(fill="x", padx=8)
            title = tk.Label(box, text="", font=_f(9), fg=COL["text"], bg=COL["row"], anchor="w",
                             justify="left", wraplength=175, height=2)
            title.pack(fill="x", padx=8, pady=(2, 0))
            meta = tk.Label(box, text="房间 %s" % (u.get("room_id") or "-"), font=_f(8),
                            fg=COL["muted"], bg=COL["row"], anchor="w", wraplength=175)
            meta.pack(fill="x", padx=8)
            brow = tk.Frame(box, bg=COL["row"])
            brow.pack(fill="x", padx=8, pady=(4, 8))
            self._btn(brow, "打开直播间", lambda uu=u: self._open_room(uu), "#e8f4fd",
                      fg=COL["blue_dark"], small=True).pack(side="left")
            self._btn(brow, "移除", lambda uu=u: self.act_remove_user(uu.get("mid"), uu.get("name")),
                      "#fee2e2", fg=COL["red"], small=True).pack(side="right")
            self._live_widgets[str(u.get("mid"))] = {"dot": dot, "state": state, "title": title,
                                                     "meta": meta, "user": u, "box": box}
        self.lbl_user_count.configure(text="共 %d 位" % len(users))
        self._bind_live_wheel(self.live_inner)
        self._bind_live_drag(self.live_inner)
        self._fit_live_canvas()

    def _bind_live_drag(self, widget):
        """给卡片及内部文字标签绑定拖动排序事件（按钮除外，按钮保留点击功能）。"""
        if isinstance(widget, tk.Button):
            return
        try:
            widget.configure(cursor="fleur")
        except tk.TclError:
            pass
        widget.bind("<ButtonPress-1>", self._drag_start, add="+")
        widget.bind("<B1-Motion>", self._drag_motion, add="+")
        widget.bind("<ButtonRelease-1>", self._drag_end, add="+")
        for child in widget.winfo_children():
            self._bind_live_drag(child)

    def _drag_start(self, event):
        """按下卡片：把卡片从网格里“拿起来”（悬浮跟随鼠标），原位留空。"""
        w = event.widget
        box0 = None
        while w is not None:
            for v in self._live_widgets.values():
                if v["box"] is w:
                    box0 = w
                    break
            if box0 is not None:
                break
            w = getattr(w, "master", None)
        if box0 is None:
            return
        mid = None
        for m, v in self._live_widgets.items():
            if v["box"] is box0:
                mid = m
                break
        if mid is None:
            return
        users = (self.app.cfg.get("bilibili") or {}).get("users") or []
        mids = [str(u.get("mid")) for u in users]
        if mid not in mids:
            return
        inner = self.live_inner
        try:
            inner.update_idletasks()
            bw = max(box0.winfo_width(), 1)
            bh = max(box0.winfo_height(), 1)
            bx, by = box0.winfo_x(), box0.winfo_y()
            inner_w = max(inner.winfo_width(), 1)
            inner_h = max(inner.winfo_height(), 1)
            # 固定容器尺寸，避免拿起来后网格塌缩导致其它卡片乱跳
            inner.grid_propagate(False)
            inner.configure(width=inner_w, height=inner_h)
            box0.grid_forget()
            box0.place(x=bx, y=by, width=bw, height=bh)
            box0.lift()
            box0.configure(highlightbackground=COL["blue"], highlightthickness=2)
            box0.update_idletasks()
            inner.update_idletasks()
        except tk.TclError:
            return
        self._drag = {
            "mid": mid, "order": mids, "x": event.x_root, "y": event.y_root,
            "moved": False, "box": box0, "bw": bw, "bh": bh,
            "off_x": event.x_root - box0.winfo_rootx(),
            "off_y": event.y_root - box0.winfo_rooty(),
            "inner_w": inner_w, "inner_h": inner_h,
        }
        self._regrid_with_hole(mids, mid)

    def _drag_motion(self, event):
        d = self._drag
        if not d:
            return
        box = d["box"]
        inner = self.live_inner
        try:
            ix, iy = inner.winfo_rootx(), inner.winfo_rooty()
            px = event.x_root - ix - d["off_x"]
            py = event.y_root - iy - d["off_y"]
            px = max(0, min(px, max(0, d["inner_w"] - d["bw"])))
            py = max(0, min(py, max(0, d["inner_h"] - d["bh"])))
            box.place_configure(x=px, y=py)
            # 立即重绘，避免 Windows 下 place 移动控件留下残影（拖影）
            box.update_idletasks()
            self.live_inner.update_idletasks()
        except tk.TclError:
            return
        if not d["moved"] and abs(event.x_root - d["x"]) < 4 and abs(event.y_root - d["y"]) < 4:
            return
        others = [m for m in d["order"] if m != d["mid"]]
        before = self._insert_index(others, event.x_root, event.y_root)
        order = others[:before] + [d["mid"]] + others[before:]
        if order != d["order"]:
            d["order"] = order
            d["moved"] = True
            self._regrid_with_hole(order, d["mid"])

    def _insert_index(self, others, px_root, py_root):
        """按指针位置计算插入到第几个（行优先比较：卡片中心在指针之前则计数）。"""
        before = 0
        for m in others:
            w = self._live_widgets.get(m)
            if not w:
                continue
            b = w["box"]
            try:
                bx, by = b.winfo_rootx(), b.winfo_rooty()
                bw, bh = b.winfo_width(), b.winfo_height()
            except tk.TclError:
                continue
            if bw <= 0 or bh <= 0:
                continue
            cx, cy = bx + bw / 2.0, by + bh / 2.0
            if py_root > cy + bh * 0.15:
                before += 1
            elif abs(py_root - cy) <= bh * 0.35 and px_root > cx - bw * 0.15:
                before += 1
        return before

    def _regrid_with_hole(self, order, hole_mid):
        """按 order 重排其余卡片，hole_mid 的位置留空（它正被鼠标拿着）。"""
        new_widgets = {}
        for i, mid in enumerate(order):
            w = self._live_widgets.get(mid)
            if not w:
                continue
            if mid != hole_mid:
                try:
                    row, col = divmod(i, self.LIVE_COLS)
                    w["box"].grid_configure(row=row, column=col, sticky="nsew",
                                            padx=4, pady=4)
                except tk.TclError:
                    pass
            new_widgets[mid] = w
        self._live_widgets = new_widgets

    def _drag_end(self, event):
        """松手：把卡片放进当前空位（吸附回网格），有移动则保存顺序。"""
        d = self._drag
        self._drag = None
        if not d:
            return
        box = d["box"]
        try:
            box.place_forget()
            box.configure(highlightbackground=COL["border"], highlightthickness=1)
        except tk.TclError:
            pass
        try:
            self.live_inner.grid_propagate(True)
            self.live_inner.configure(width=0, height=0)
        except tk.TclError:
            pass
        order = d["order"]
        self._live_widgets = {m: self._live_widgets[m] for m in order if m in self._live_widgets}
        for i, mid in enumerate(order):
            w = self._live_widgets.get(mid)
            if not w:
                continue
            try:
                row, col = divmod(i, self.LIVE_COLS)
                # 被拿起的卡片经过 grid_forget 会丢掉 sticky/padx/pady，这里必须重新指定，
                # 否则落回网格后会缩成内容宽度、位置错乱。
                w["box"].grid_configure(row=row, column=col, sticky="nsew", padx=4, pady=4)
            except tk.TclError:
                pass
        self._fit_live_canvas()
        if not d["moved"]:
            return
        users = (self.app.cfg.get("bilibili") or {}).get("users") or []
        by_mid = {str(u.get("mid")): u for u in users}
        new_users = [by_mid[m] for m in order if m in by_mid]
        if len(new_users) != len(users) or [str(u.get("mid")) for u in new_users] == [str(u.get("mid")) for u in users]:
            return
        self.app.cfg.setdefault("bilibili", {})["users"] = new_users
        self._patch({"bilibili": {"users": new_users}}, "已调整关注顺序")

    def _fit_live_canvas(self):
        try:
            self.live_inner.update_idletasks()
            req_h = self.live_inner.winfo_reqheight()
            self.live_canvas.configure(height=max(110, min(req_h, self.LIVE_MAX_H)),
                                       scrollregion=(0, 0, self.live_inner.winfo_reqwidth(), req_h))
            self.live_canvas.yview_moveto(0)
        except tk.TclError:
            pass

    def _sync_users_view(self):
        """配置里的 UP 列表变了（界面添加/移除 或 外部 API 修改）就重建卡片。"""
        if self._drag is not None:
            return
        users = (self.app.cfg.get("bilibili") or {}).get("users") or []
        mids = [str(u.get("mid")) for u in users]
        if mids != list(self._live_widgets.keys()):
            self._rebuild_live_cards()

    def act_open_multiview(self):
        """打开「cos监控老大爷」多路直播同屏页面（本机浏览器）。"""
        ctl = self.app.cfg.get("control") or {}
        host = ctl.get("host") or "127.0.0.1"
        if host in ("0.0.0.0", "::", ""):
            host = "127.0.0.1"
        port = int(ctl.get("port") or 8790)
        url = "http://%s:%s/multiview" % (host, port)
        tok = ctl.get("token") or ""
        if tok:
            url += "?token=" + urllib.parse.quote(tok)
        try:
            webbrowser.open(url)
            self.set_msg("已打开多画面：cos监控老大爷", True)
        except Exception as e:  # noqa: BLE001
            messagebox.showinfo("cos监控老大爷", "无法自动打开浏览器，请手动访问：\n%s" % url)
            LOG.warning("打开多画面失败: %r", e)

    def act_toggle_sidebar(self):
        """右侧抽屉：收起 / 展开。"""
        if self._sidebar_collapsed:
            self.nb.grid()
            self._sidebar_collapsed = False
            self.btn_drawer.configure(text="»\n收起")
        else:
            self.nb.grid_remove()
            self._sidebar_collapsed = True
            self.btn_drawer.configure(text="«\n展开")

    def _open_room(self, u):
        live = (self._snapshot.get("live_now") or {}).get(u.get("name")) or {}
        url = live.get("url") or "https://live.bilibili.com/%s" % (u.get("room_id") or "")
        try:
            webbrowser.open(url)
        except Exception:  # noqa: BLE001
            messagebox.showinfo("直播间", url)

    # ------------------------------------------------------------------ 添加 / 移除关注 UP
    def act_open_add_user(self):
        """弹出“添加关注 UP 主”窗口：支持昵称搜索、UID、空间链接、直播间链接。"""
        win = tk.Toplevel(self.root)
        win.title("添加关注 UP 主")
        win.geometry("580x470")
        win.configure(bg=COL["card"])
        win.transient(self.root)

        tk.Label(win, text="输入 B 站昵称 / UID / 空间链接 / 直播间链接", font=_f(10, True),
                 fg=COL["text"], bg=COL["card"], anchor="w").pack(fill="x", padx=14, pady=(12, 4))
        row = tk.Frame(win, bg=COL["card"])
        row.pack(fill="x", padx=14)
        var_kw = tk.StringVar()
        ent = tk.Entry(row, textvariable=var_kw, font=_f(10), relief="flat", bg=COL["row"],
                       highlightbackground=COL["border"], highlightthickness=1)
        ent.pack(side="left", fill="x", expand=True, ipady=4)
        self._btn(row, "搜索", lambda: do_search(), COL["blue_dark"], small=True).pack(
            side="left", padx=(6, 0))
        lbl_status = tk.Label(win, text="填昵称关键词搜索；或直接填 UID / 粘贴主页、直播间链接",
                              font=_f(9), fg=COL["muted"], bg=COL["card"], anchor="w",
                              justify="left", wraplength=540)
        lbl_status.pack(fill="x", padx=14, pady=(4, 6))
        lb = tk.Listbox(win, font=_f(10), bg=COL["row"], relief="flat",
                        selectbackground=COL["blue"], selectforeground="white",
                        highlightbackground=COL["border"], highlightthickness=1, height=11,
                        activestyle="none", exportselection=False)
        lb.pack(fill="both", expand=True, padx=14)
        foot = tk.Frame(win, bg=COL["card"])
        foot.pack(fill="x", padx=14, pady=10)
        self._btn(foot, "添加并开始监控", lambda: do_add(), COL["green"]).pack(side="left")
        self._btn(foot, "关闭", win.destroy, "#e2e8f0", fg=COL["text"]).pack(side="right")
        tk.Label(foot, text="双击候选也可直接添加", font=_f(8), fg=COL["muted"], bg=COL["card"]).pack(
            side="left", padx=10)

        state = {"items": [], "busy": False}

        def show_items(items):
            state["items"] = items
            lb.delete(0, "end")
            for it in items:
                fans = int(it.get("fans") or 0)
                fans_txt = ("%.1f 万粉" % (fans / 10000.0)) if fans >= 10000 else ("%d 粉" % fans)
                verify = (" · " + it["verify"]) if it.get("verify") else ""
                lb.insert("end", "%s（UID %s · %s%s）" % (it.get("name") or "?", it.get("mid"),
                                                          fans_txt, verify))

        def do_search(_evt=None):
            if state["busy"]:
                return
            text = var_kw.get().strip()
            if not text:
                lbl_status.configure(text="请先输入昵称、UID 或链接", fg=COL["red"])
                return
            state["busy"] = True
            lbl_status.configure(text="正在搜索…", fg=COL["muted"])
            lb.delete(0, "end")
            state["items"] = []
            from sources import fetch_user_info, resolve_user_input, search_users

            def work():
                mid, note = resolve_user_input(text)
                if mid:
                    info = fetch_user_info(mid)
                    if "error" in info:
                        return {"error": "UID %s 查询失败：%s" % (mid, info["error"])}
                    return {"items": [info], "note": note, "single": True}
                if note:
                    return {"error": note}
                res = search_users(text, limit=12)
                if isinstance(res, dict) and "error" in res:
                    return {"error": "搜索失败：%s" % res["error"]}
                return {"items": [r for r in res if r.get("mid")], "note": ""}

            def done(res):
                state["busy"] = False
                if not win.winfo_exists():
                    return
                if res.get("error"):
                    lbl_status.configure(text=res["error"], fg=COL["red"])
                    return
                items = res.get("items") or []
                if not items:
                    lbl_status.configure(text="没有搜到相关 UP 主，换个关键词，或直接填 UID / 链接",
                                         fg=COL["amber"])
                    return
                show_items(items)
                if res.get("single"):
                    lb.selection_set(0)
                    msg = (res.get("note") or "已定位到 1 位 UP 主")
                    msg += "，点“添加并开始监控”即可"
                else:
                    msg = "找到 %d 位候选，选中后点“添加并开始监控”（或双击）" % len(items)
                lbl_status.configure(text=msg, fg=COL["muted"])

            self._bg(work, done)

        def do_add(_evt=None):
            if state["busy"]:
                return
            sel = lb.curselection()
            if not sel:
                lbl_status.configure(text="请先在列表里选中一位 UP 主", fg=COL["amber"])
                return
            it = state["items"][sel[0]]
            mid = int(it["mid"])
            cur = (self.app.cfg.get("bilibili") or {}).get("users") or []
            if any(int(u.get("mid", 0)) == mid for u in cur):
                lbl_status.configure(text="%s（UID %s）已在关注列表中" % (it.get("name"), mid),
                                     fg=COL["amber"])
                return
            state["busy"] = True
            lbl_status.configure(text="正在获取直播间信息并添加…", fg=COL["muted"])
            from sources import fetch_user_info

            def work():
                info = fetch_user_info(mid)
                if "error" in info:
                    return {"error": "获取 UP 主资料失败：%s" % info["error"]}
                return {"info": info}

            def done(res):
                state["busy"] = False
                if not win.winfo_exists():
                    return
                if res.get("error"):
                    lbl_status.configure(text=res["error"], fg=COL["red"])
                    return
                if self._add_user(res["info"]):
                    win.destroy()

            self._bg(work, done)

        ent.bind("<Return>", do_search)
        lb.bind("<Double-Button-1>", do_add)
        ent.focus_set()

    def _add_user(self, info):
        """把 fetch_user_info 的结果写入配置（热更新 + 自动出卡片）。返回是否成功。"""
        users = list((self.app.cfg.get("bilibili") or {}).get("users") or [])
        mid = int(info["mid"])
        if any(int(u.get("mid", 0)) == mid for u in users):
            self._info("已在关注中", "%s（UID %s）已经在监控列表里了。" % (info.get("name"), mid))
            return False
        item = {"name": info["name"], "mid": mid}
        if info.get("room_id"):
            item["room_id"] = int(info["room_id"])
        users.append(item)
        ok = self._patch({"bilibili": {"users": users}},
                         "已添加关注：%s（UID %s）· 首轮静默建基线，不补推历史" % (info["name"], mid))
        if ok:
            try:
                self.app.monitor.request_poll(content=False)
            except Exception:  # noqa: BLE001
                pass
        return ok

    def act_remove_user(self, mid, name):
        try:
            mid = int(mid)
        except (TypeError, ValueError):
            return
        if not messagebox.askyesno(
                "移除关注", "不再监控 %s（UID %s）？\n会同时删除它的直播卡片与去重记录。"
                % (name, mid), parent=self.root):
            return
        users = [u for u in ((self.app.cfg.get("bilibili") or {}).get("users") or [])
                 if int(u.get("mid", 0)) != mid]
        if not users:
            messagebox.showwarning("不能移除", "至少保留 1 位监控对象。", parent=self.root)
            return
        self._patch({"bilibili": {"users": users}}, "已移除关注：%s（UID %s）" % (name, mid))

    # ------------------------------------------------------------------ 左列：内容监控
    def _build_content_card(self, parent):
        inner = self._card(parent, "内容监控（投稿 / 动态 / 毛怪帖子）")
        self.lbl_content = tk.Label(inner, text="等待首次内容检查…", font=_f(9), fg=COL["text"],
                                    bg=COL["card"], anchor="w", justify="left")
        self.lbl_content.pack(fill="x")

    # ------------------------------------------------------------------ 左列：推送目标
    def _build_targets_card(self, parent):
        inner = self._card(parent, "推送目标（好友 / QQ 群）")
        cols = tk.Frame(inner, bg=COL["card"])
        cols.pack(fill="x")
        # 好友
        lf = tk.Frame(cols, bg=COL["card"])
        lf.pack(side="left", fill="both", expand=True, padx=(0, 8))
        tk.Label(lf, text="推送好友 QQ", font=_f(9, True), fg=COL["muted"], bg=COL["card"],
                 anchor="w").pack(fill="x")
        self.lb_friends = self._listbox(lf, height=3)
        row = tk.Frame(lf, bg=COL["card"])
        row.pack(fill="x", pady=(4, 0))
        self.ent_friend = tk.Entry(row, font=_f(10), relief="flat", bg=COL["row"],
                                   highlightbackground=COL["border"], highlightthickness=1, width=14)
        self.ent_friend.pack(side="left", ipady=3)
        self._btn(row, "添加", self.act_add_friend, COL["green"], small=True).pack(side="left", padx=3)
        self._btn(row, "删除选中", self.act_del_friend, COL["red"], small=True).pack(side="left")
        # 群
        rf = tk.Frame(cols, bg=COL["card"])
        rf.pack(side="left", fill="both", expand=True)
        tk.Label(rf, text="推送 QQ 群", font=_f(9, True), fg=COL["muted"], bg=COL["card"],
                 anchor="w").pack(fill="x")
        self.lb_groups = self._listbox(rf, height=3)
        row2 = tk.Frame(rf, bg=COL["card"])
        row2.pack(fill="x", pady=(4, 0))
        self.ent_group = tk.Entry(row2, font=_f(10), relief="flat", bg=COL["row"],
                                  highlightbackground=COL["border"], highlightthickness=1, width=14)
        self.ent_group.pack(side="left", ipady=3)
        self._btn(row2, "添加", self.act_add_group, COL["green"], small=True).pack(side="left", padx=3)
        self._btn(row2, "删除选中", self.act_del_group, COL["red"], small=True).pack(side="left")
        # 拉取好友
        row3 = tk.Frame(inner, bg=COL["card"])
        row3.pack(fill="x", pady=(6, 0))
        self._btn(row3, "从 QQ 拉取好友列表…", self.act_fetch_friends, "#f1f5f9",
                  fg=COL["blue_dark"], small=True).pack(side="left")
        tk.Label(row3, text="（小号登录后可用，双击好友即可加入推送）", font=_f(8),
                 fg=COL["muted"], bg=COL["card"]).pack(side="left", padx=6)

    def _listbox(self, parent, height=4):
        lb = tk.Listbox(parent, height=height, font=_f(10), relief="flat", bg=COL["row"],
                        highlightbackground=COL["border"], highlightthickness=1,
                        selectbackground=COL["blue"], selectforeground="white",
                        activestyle="none", exportselection=False)
        lb.pack(fill="x")
        return lb

    # ------------------------------------------------------------------ 右列：概览
    def _build_overview(self, parent):
        box = tk.Frame(parent, bg=COL["card"])
        box.pack(fill="both", expand=True, padx=12, pady=12)
        self.ov_labels = {}
        rows = [("run", "运行状态"), ("qq", "QQ 协议端"), ("login", "登录小号"),
                ("targets", "推送目标"), ("poll", "最近检查"), ("push", "推送统计"),
                ("last_push", "最近推送"), ("api", "控制 API"), ("files", "配置与日志")]
        for i, (key, title) in enumerate(rows):
            tk.Label(box, text=title, font=_f(9, True), fg=COL["muted"], bg=COL["card"],
                     anchor="w", width=8).grid(row=i, column=0, sticky="nw", pady=4)
            v = tk.Label(box, text="-", font=_f(9), fg=COL["text"], bg=COL["card"], anchor="w",
                         justify="left", wraplength=290)
            v.grid(row=i, column=1, sticky="w", pady=4)
            self.ov_labels[key] = v
        tk.Label(box, text="数据源最近错误", font=_f(9, True), fg=COL["muted"], bg=COL["card"],
                 anchor="w").grid(row=len(rows), column=0, columnspan=2, sticky="w", pady=(8, 2))
        self.ov_errs = tk.Label(box, text="无", font=_f(9), fg=COL["green"], bg=COL["card"],
                                anchor="w", justify="left", wraplength=380)
        self.ov_errs.grid(row=len(rows) + 1, column=0, columnspan=2, sticky="w")

    # ------------------------------------------------------------------ 右列：频率/开关
    def _build_freq(self, parent):
        box = tk.Frame(parent, bg=COL["card"])
        box.pack(fill="both", expand=True, padx=12, pady=12)
        self.var_int_live = tk.StringVar()
        self.var_int_active = tk.StringVar()
        self.var_int_content = tk.StringVar()
        self.var_watch_videos = tk.BooleanVar(value=True)
        self.var_watch_dyn = tk.BooleanVar(value=True)
        self.var_maoguai = tk.BooleanVar(value=True)
        rows = [("开播检测间隔（秒）", self.var_int_live, 20, 600, "所有人，轮询是否开播"),
                ("开播中复查间隔（秒）", self.var_int_active, 10, 300, "只查正在直播的人，用于检测下播"),
                ("内容检测间隔（秒）", self.var_int_content, 60, 3600, "投稿 / 动态 / 毛怪帖子")]
        for i, (label, var, mn, mx, hint) in enumerate(rows):
            tk.Label(box, text=label, font=_f(10), fg=COL["text"], bg=COL["card"],
                     anchor="w").grid(row=i, column=0, sticky="w", pady=(8, 0))
            sp = tk.Spinbox(box, from_=mn, to=mx, increment=5, textvariable=var, width=7,
                            font=_f(10), relief="flat", bg=COL["row"], highlightbackground=COL["border"],
                            highlightthickness=1)
            sp.grid(row=i, column=1, sticky="w", padx=8, pady=(8, 0))
            tk.Label(box, text=hint, font=_f(8), fg=COL["muted"], bg=COL["card"],
                     anchor="w").grid(row=i + 1, column=0, columnspan=2, sticky="w")
        tk.Label(box, text="监控内容开关", font=_f(10, True), fg=COL["blue_dark"], bg=COL["card"],
                 anchor="w").grid(row=6, column=0, columnspan=2, sticky="w", pady=(16, 4))
        for j, (text, var) in enumerate([("B站 新投稿（视频）", self.var_watch_videos),
                                         ("B站 新动态", self.var_watch_dyn),
                                         ("毛怪俱乐部 hanserLIVE 帖子", self.var_maoguai)]):
            tk.Checkbutton(box, text=text, variable=var, font=_f(10), fg=COL["text"],
                           bg=COL["card"], activebackground=COL["card"], selectcolor=COL["card"],
                           anchor="w", highlightthickness=0).grid(row=7 + j, column=0, columnspan=2,
                                                                  sticky="w", pady=2)
        b = self._btn(box, "保存并立即生效", self.act_apply_freq, COL["blue_dark"], width=16)
        b.grid(row=12, column=0, columnspan=2, sticky="w", pady=(18, 0))
        tk.Label(box, text="保存后写入 config.json 并热更新，无需重启。", font=_f(8),
                 fg=COL["muted"], bg=COL["card"]).grid(row=13, column=0, columnspan=2, sticky="w",
                                                       pady=(6, 0))

    # ------------------------------------------------------------------ 右列：QQ 协议端
    def _build_qq(self, parent):
        box = tk.Frame(parent, bg=COL["card"])
        box.pack(fill="both", expand=True, padx=12, pady=12)
        self.qq_labels = {}
        for i, (key, title) in enumerate([("state", "协议端状态"), ("login", "当前登录"),
                                          ("webui", "WebUI 地址"), ("onebot", "OneBot HTTP")]):
            tk.Label(box, text=title, font=_f(9, True), fg=COL["muted"], bg=COL["card"],
                     anchor="w", width=10).grid(row=i, column=0, sticky="nw", pady=4)
            v = tk.Label(box, text="-", font=_f(9), fg=COL["text"], bg=COL["card"], anchor="w",
                         justify="left", wraplength=270)
            v.grid(row=i, column=1, sticky="w", pady=4)
            self.qq_labels[key] = v
        tk.Label(box, text="小号 QQ（自动登录用）", font=_f(10), fg=COL["text"], bg=COL["card"],
                 anchor="w").grid(row=5, column=0, columnspan=2, sticky="w", pady=(10, 2))
        row = tk.Frame(box, bg=COL["card"])
        row.grid(row=6, column=0, columnspan=2, sticky="w")
        self.var_account = tk.StringVar()
        tk.Entry(row, textvariable=self.var_account, font=_f(10), relief="flat", bg=COL["row"],
                 highlightbackground=COL["border"], highlightthickness=1, width=16).pack(side="left",
                                                                                        ipady=3)
        self._btn(row, "保存账号", self.act_save_account, COL["blue_dark"], small=True).pack(
            side="left", padx=6)
        row2 = tk.Frame(box, bg=COL["card"])
        row2.grid(row=7, column=0, columnspan=2, sticky="w", pady=(14, 0))
        self._btn(row2, "启动协议端", self.act_qq_start, COL["green"]).pack(side="left")
        self._btn(row2, "停止协议端", self.act_qq_stop, COL["red"]).pack(side="left", padx=6)
        row3 = tk.Frame(box, bg=COL["card"])
        row3.grid(row=8, column=0, columnspan=2, sticky="w", pady=(8, 0))
        self._btn(row3, "查看登录二维码", self.act_show_qr, "#f1f5f9", fg=COL["blue_dark"]).pack(
            side="left")
        self._btn(row3, "打开协议端网页", self.act_open_webui, "#f1f5f9",
                  fg=COL["blue_dark"]).pack(side="left", padx=6)
        tk.Label(box, text="说明：重登/换号时启动协议端后用手机 QQ 小号扫码；协议端在线时监控会把消息经它发到 QQ。",
                 font=_f(8), fg=COL["muted"], bg=COL["card"], justify="left", wraplength=380).grid(
            row=9, column=0, columnspan=2, sticky="w", pady=(14, 0))

    # ------------------------------------------------------------------ 右列：日志
    def _build_logs(self, parent):
        box = tk.Frame(parent, bg=COL["card"])
        box.pack(fill="both", expand=True, padx=10, pady=10)
        row = tk.Frame(box, bg=COL["card"])
        row.pack(fill="x")
        self.var_log_src = tk.StringVar(value="app")
        cb = ttk.Combobox(row, textvariable=self.var_log_src, values=["app", "monitor", "llbot"],
                          width=8, state="readonly", font=_f(9))
        cb.pack(side="left")
        self.var_log_auto = tk.BooleanVar(value=True)
        tk.Checkbutton(row, text="自动刷新", variable=self.var_log_auto, font=_f(9),
                       fg=COL["muted"], bg=COL["card"], activebackground=COL["card"],
                       selectcolor=COL["card"], highlightthickness=0).pack(side="left", padx=6)
        self._btn(row, "刷新", self.act_refresh_logs, COL["blue_dark"], small=True).pack(side="left")
        self._btn(row, "打开日志目录", self.act_open_logs_dir, "#f1f5f9", fg=COL["blue_dark"],
                  small=True).pack(side="left", padx=6)
        frame = tk.Frame(box, bg=COL["card"])
        frame.pack(fill="both", expand=True, pady=(6, 0))
        self.txt_log = tk.Text(frame, font=("Consolas", 9), bg="#0f172a", fg="#e2e8f0",
                               relief="flat", wrap="none", state="disabled", height=20)
        sb = ttk.Scrollbar(frame, orient="vertical", command=self.txt_log.yview)
        self.txt_log.configure(yscrollcommand=sb.set)
        sb.pack(side="right", fill="y")
        self.txt_log.pack(side="left", fill="both", expand=True)

    # ------------------------------------------------------------------ 右列：AI 接口
    def _build_ai(self, parent):
        box = tk.Frame(parent, bg=COL["card"])
        box.pack(fill="both", expand=True, padx=12, pady=12)
        ctl = self.app.cfg.get("control") or {}
        base = "http://%s:%s" % (ctl.get("host", "127.0.0.1"), ctl.get("port", 8790))
        tk.Label(box, text="本地控制 API（供其他 AI Agent / 脚本调用）", font=_f(10, True),
                 fg=COL["blue_dark"], bg=COL["card"], anchor="w").pack(fill="x")
        row = tk.Frame(box, bg=COL["card"])
        row.pack(fill="x", pady=(4, 8))
        self.var_api = tk.StringVar(value=base)
        tk.Entry(row, textvariable=self.var_api, font=("Consolas", 10), relief="flat", bg=COL["row"],
                 highlightbackground=COL["border"], highlightthickness=1, width=26,
                 state="readonly").pack(side="left", ipady=3)
        self._btn(row, "复制", self.act_copy_api, COL["blue_dark"], small=True).pack(side="left", padx=4)
        self.txt_api = tk.Text(box, font=("Consolas", 9), bg=COL["row"], fg=COL["text"],
                               relief="flat", wrap="word", height=24, highlightthickness=0)
        self.txt_api.pack(fill="both", expand=True)
        try:
            m = self.app.manifest()
            lines = [m.get("description", ""), "", "鉴权：" + str(m.get("auth", "无")), ""]
            for t in m.get("tools", []):
                lines.append("%-4s %-26s %s" % (t.get("method", ""), t.get("path", ""),
                                                t.get("name", "")))
                lines.append("     " + (t.get("description") or "")[:90])
            self.txt_api.insert("1.0", "\n".join(lines))
        except Exception as e:  # noqa: BLE001
            self.txt_api.insert("1.0", "读取工具清单失败: %r" % e)
        self.txt_api.configure(state="disabled")

    # ------------------------------------------------------------------ 载入配置到界面
    def _load_config_to_ui(self):
        cfg = self.app.cfg
        self.var_int_live.set(str(cfg.get("interval_live", 40)))
        self.var_int_active.set(str(cfg.get("interval_live_active", 20)))
        self.var_int_content.set(str(cfg.get("interval_content", 60)))
        b = cfg.get("bilibili") or {}
        self.var_watch_videos.set(bool(b.get("watch_videos", True)))
        self.var_watch_dyn.set(bool(b.get("watch_dynamics", True)))
        self.var_maoguai.set(bool((cfg.get("maoguai") or {}).get("enabled", True)))
        self.var_account.set(str((cfg.get("qqbot") or {}).get("account") or ""))
        self._refresh_targets_list()
        self._sync_users_view()

    def _refresh_targets_list(self):
        push = (self.app.cfg.get("push") or {})
        self.lb_friends.delete(0, "end")
        for x in push.get("private_targets") or []:
            self.lb_friends.insert("end", str(x))
        self.lb_groups.delete(0, "end")
        for x in push.get("group_targets") or []:
            self.lb_groups.insert("end", str(x))

    # ------------------------------------------------------------------ 提示消息
    def set_msg(self, text, ok=True):
        try:
            self.lbl_msg.configure(text=text, fg=COL["green"] if ok else COL["red"])
        except tk.TclError:
            pass

    def _err(self, title, text):
        messagebox.showerror(title, str(text)[:800], parent=self.root)

    def _info(self, title, text):
        messagebox.showinfo(title, str(text)[:800], parent=self.root)

    def _bg(self, fn, done=None):
        """后台线程执行耗时操作，结束回到 UI 线程。"""
        def run():
            try:
                res = fn()
            except Exception as e:  # noqa: BLE001
                res = {"ok": False, "error": repr(e)}
            if done:
                try:
                    self.root.after(0, lambda: done(res))
                except tk.TclError:
                    pass
        threading.Thread(target=run, daemon=True).start()

    # ------------------------------------------------------------------ 按钮动作
    def _patch(self, patch, ok_msg):
        code, res = self.app.patch_config(patch)
        if code == 200:
            self._load_config_to_ui()
            self.set_msg(ok_msg, True)
            return True
        self._err("保存失败", res.get("error", "未知错误"))
        self.set_msg("保存配置失败", False)
        return False

    def act_toggle_pause(self):
        mon = self.app.monitor
        if not self._paused():
            mon.pause = True
            self.btn_pause.configure(text="继续监控")
            self.set_msg("已暂停（后台线程保留，不再轮询）")
        else:
            mon.pause = False
            self.btn_pause.configure(text="暂停监控")
            self.set_msg("监控已继续")

    def _paused(self):
        return bool(getattr(self.app.monitor, "pause", False))

    def act_poll(self):
        self.set_msg("正在立即检测（约 10–30 秒）…")
        def done(res):
            if isinstance(res, tuple):
                code, obj = res
                if code == 200:
                    self.set_msg("立即检测完成", True)
                else:
                    self._err("检测失败", obj.get("error", obj))
            else:
                self._err("检测失败", res)
        self._bg(lambda: self.app.poll(True), done)

    def act_test_push(self):
        self.set_msg("正在发送测试消息…")
        def done(res):
            code, obj = (res if isinstance(res, tuple) else (500, res))
            if code == 200:
                self.set_msg("测试消息已发送 → %s" % obj.get("targets", ""), True)
                self._info("测试推送成功", "已发送到：%s" % obj.get("targets", ""))
            else:
                errs = obj.get("errors") if isinstance(obj, dict) else obj
                self.set_msg("测试推送失败：%s" % errs, False)
                self._err("测试推送失败", errs)
        self._bg(lambda: self.app.test_push(), done)

    def act_reset(self):
        if not messagebox.askyesno("重置基线", "将清空去重状态，下一轮重新建立基线（不会补推历史内容）。\n继续吗？",
                                   parent=self.root):
            return
        def done(res):
            if isinstance(res, tuple):
                code, obj = res
                if code == 200:
                    self.set_msg("已重置基线，下轮重新建立")
                else:
                    self._err("重置失败", obj)
            else:
                self._err("重置失败", res)
        self._bg(lambda: self.app.reset_baseline(), done)

    def _parse_ids(self, text):
        out = []
        for piece in (text or "").replace("，", ",").replace("；", ",").replace(";", ",").replace(
                " ", ",").split(","):
            piece = piece.strip()
            if not piece:
                continue
            if not piece.isdigit():
                messagebox.showwarning("格式有误", "请输入数字 QQ 号 / 群号：%s" % piece, parent=self.root)
                return None
            out.append(int(piece))
        return out

    def act_add_friend(self):
        ids = self._parse_ids(self.ent_friend.get())
        if ids is None:
            return
        if not ids:
            return
        push = self.app.cfg.get("push") or {}
        cur = [int(x) for x in (push.get("private_targets") or [])]
        new = cur + [x for x in ids if x not in cur]
        if self._patch({"push": {"private_targets": new}}, "已添加推送好友 %s" % ids):
            self.ent_friend.delete(0, "end")

    def act_del_friend(self):
        sel = self.lb_friends.curselection()
        if not sel:
            return
        cur = [int(x) for x in (self.app.cfg.get("push") or {}).get("private_targets") or []]
        drop = cur[sel[0]]
        new = [x for x in cur if x != drop]
        self._patch({"push": {"private_targets": new}}, "已移除推送好友 %s" % drop)

    def act_add_group(self):
        ids = self._parse_ids(self.ent_group.get())
        if ids is None or not ids:
            return
        push = self.app.cfg.get("push") or {}
        cur = [int(x) for x in (push.get("group_targets") or [])]
        new = cur + [x for x in ids if x not in cur]
        if self._patch({"push": {"group_targets": new}}, "已添加推送群 %s" % ids):
            self.ent_group.delete(0, "end")

    def act_del_group(self):
        sel = self.lb_groups.curselection()
        if not sel:
            return
        cur = [int(x) for x in (self.app.cfg.get("push") or {}).get("group_targets") or []]
        drop = cur[sel[0]]
        new = [x for x in cur if x != drop]
        self._patch({"push": {"group_targets": new}}, "已移除推送群 %s" % drop)

    def act_apply_freq(self):
        try:
            live = int(float(self.var_int_live.get()))
            active = int(float(self.var_int_active.get()))
            content = int(float(self.var_int_content.get()))
        except ValueError:
            messagebox.showwarning("格式有误", "间隔必须是整数秒", parent=self.root)
            return
        if live < 10 or active < 5 or content < 30:
            messagebox.showwarning("数值过小", "开播≥10秒、复查≥5秒、内容≥30秒（太快易被 B 站风控）",
                                   parent=self.root)
            return
        patch = {"interval_live": live, "interval_live_active": active, "interval_content": content,
                 "bilibili": {"watch_videos": bool(self.var_watch_videos.get()),
                              "watch_dynamics": bool(self.var_watch_dyn.get())},
                 "maoguai": {"enabled": bool(self.var_maoguai.get())}}
        self._patch(patch, "频率/开关已保存并生效")

    def act_save_account(self):
        uin = self.var_account.get().strip()
        if uin and not uin.isdigit():
            messagebox.showwarning("格式有误", "QQ 号必须是数字", parent=self.root)
            return
        if not self._patch({"qqbot": {"account": uin}}, "已保存小号 QQ：%s" % uin):
            return
        ok, msg = self.app.llbot.set_auto_login(uin) if uin else (False, "未填写 QQ 号")
        self.set_msg(msg, ok)

    def act_qq_start(self):
        self.set_msg("正在启动 QQ 协议端（最长等待约 75 秒）…")
        def done(res):
            if isinstance(res, dict) and (res.get("started") or res.get("reason") == "already_running"):
                self.set_msg("QQ 协议端已就绪", True)
            else:
                self.set_msg("启动 QQ 协议端未成功：%s" % res, False)
                self._err("启动 QQ 协议端", res)
        self._bg(lambda: self.app.llbot.start(), done)

    def act_qq_stop(self):
        if not messagebox.askyesno("停止协议端", "停止后 QQ 消息将发不出去，直到再次启动。继续吗？", parent=self.root):
            return
        self._bg(lambda: self.app.llbot.stop(), lambda res: self.set_msg("已请求停止协议端：%s" % res, True))

    def act_open_webui(self):
        url = ((self.app.cfg.get("qqbot") or {}).get("webui_http") or "http://127.0.0.1:3080")
        try:
            webbrowser.open(url)
        except Exception:  # noqa: BLE001
            self._info("WebUI", url)

    def act_show_qr(self):
        qr = self.app.llbot.qrcode_info()
        if not qr:
            self._info("登录二维码", "当前没有二维码文件。\n\n若协议端刚启动等待登录，稍等几秒再点一次；\n也可点“打开协议端网页”查看登录状态。")
            return
        try:
            img = tk.PhotoImage(file=qr["path"])
            if img.width() > 280:
                img = img.subsample(2, 2)
            win = tk.Toplevel(self.root)
            win.title("QQ 登录二维码")
            win.configure(bg=COL["card"])
            tk.Label(win, text="请用手机 QQ（小号）扫码登录", font=_f(10, True), bg=COL["card"]).pack(padx=16, pady=8)
            lab = tk.Label(win, image=img, bg=COL["card"])
            lab.image = img
            lab.pack(padx=16)
            fresh = "新鲜" if qr.get("fresh") else "可能已过期"
            tk.Label(win, text="生成时间 %s（%s）" % (time.strftime("%H:%M:%S", time.localtime(qr["mtime"])), fresh),
                     font=_f(8), fg=COL["muted"], bg=COL["card"]).pack(pady=(6, 10))
        except Exception as e:  # noqa: BLE001
            self._err("显示二维码失败", "%r\n文件：%s" % (e, qr.get("path")))

    def act_fetch_friends(self):
        push = (self.app.cfg.get("push") or {})
        base = (push.get("onebot_http") or "").rstrip("/")
        token = push.get("access_token") or ""
        from notify import onebot_call
        self.set_msg("正在从 QQ 拉取好友列表…")
        def done(res):
            if isinstance(res, tuple) and res[0] and isinstance(res[1], list):
                self._show_friends(res[1])
                self.set_msg("已拉取 %d 位好友" % len(res[1]))
            else:
                self.set_msg("拉取好友失败", False)
                self._err("拉取好友失败", "请确认 QQ 协议端已登录在线。\n%s" % (res,))
        self._bg(lambda: onebot_call(base, token, "get_friend_list", {}, timeout=10), done)

    def _show_friends(self, friends):
        win = tk.Toplevel(self.root)
        win.title("选择要推送的 QQ 好友")
        win.geometry("380x460")
        win.configure(bg=COL["card"])
        tk.Label(win, text="双击好友即可加入 / 移除推送目标", font=_f(9), fg=COL["muted"],
                 bg=COL["card"]).pack(anchor="w", padx=12, pady=8)
        lb = tk.Listbox(win, font=_f(10), bg=COL["row"], relief="flat", selectbackground=COL["blue"],
                        highlightbackground=COL["border"], highlightthickness=1)
        lb.pack(fill="both", expand=True, padx=12, pady=(0, 12))
        cur = set(int(x) for x in ((self.app.cfg.get("push") or {}).get("private_targets") or []))

        def render():
            lb.delete(0, "end")
            for f in friends:
                uid = int(f.get("user_id") or 0)
                mark = "✓ " if uid in cur else "    "
                nick = f.get("nickname") or ""
                remark = f.get("remark") or ""
                lb.insert("end", "%s%s%s（%s）" % (mark, nick, " / " + remark if remark else "", uid))
        render()

        def toggle(_evt=None):
            sel = lb.curselection()
            if not sel:
                return
            f = friends[sel[0]]
            uid = int(f.get("user_id") or 0)
            if uid in cur:
                cur.discard(uid)
            else:
                cur.add(uid)
            render()
            self._patch({"push": {"private_targets": sorted(cur)}},
                        "推送好友已更新：%s" % sorted(cur))
        lb.bind("<Double-Button-1>", toggle)

    def act_refresh_logs(self):
        src = self.var_log_src.get()
        try:
            code, obj = self.app.read_logs(src, 300)
        except Exception as e:  # noqa: BLE001
            obj = {"lines": ["读取失败: %r" % e]}
        lines = obj.get("lines") or []
        txt = "\n".join(lines) if lines else "（日志为空）"
        self.txt_log.configure(state="normal")
        self.txt_log.delete("1.0", "end")
        self.txt_log.insert("end", txt)
        self.txt_log.see("end")
        self.txt_log.configure(state="disabled")

    def act_open_logs_dir(self):
        try:
            os.startfile(LOG_DIR)  # type: ignore[attr-defined]
        except Exception:  # noqa: BLE001
            self._info("日志目录", LOG_DIR)

    def act_copy_api(self):
        try:
            self.root.clipboard_clear()
            self.root.clipboard_append(self.var_api.get())
            self.set_msg("已复制控制 API 地址")
        except tk.TclError:
            pass

    # ------------------------------------------------------------------ 状态轮询
    def _start_status_poller(self):
        def worker():
            while not self._stop.is_set():
                try:
                    st = self.app.status()
                except Exception as e:  # noqa: BLE001
                    st = {"ok": False, "error": repr(e)}
                with self._snap_lock:
                    self._snapshot = st
                self._stop.wait(3.0)
        threading.Thread(target=worker, name="gui-status", daemon=True).start()

    def _fmt_ts(self, ts):
        if not ts:
            return "—"
        try:
            return time.strftime("%H:%M:%S", time.localtime(int(ts)))
        except Exception:  # noqa: BLE001
            return str(ts)

    def _fmt_uptime(self, sec):
        sec = int(sec or 0)
        h, m = sec // 3600, (sec % 3600) // 60
        return ("%d 小时 %d 分钟" % (h, m)) if h else ("%d 分钟" % m)

    def _tick(self):
        if self._closing:
            return
        # 再次双击程序 / 调用 API /show：把已有窗口从托盘或最小化状态叫回前台
        ev = getattr(self.app, "show_event", None)
        if ev is not None and ev.is_set():
            ev.clear()
            self.show_window()
        # 外部停止请求（BiliMonitor.exe stop / 控制 API /shutdown）也要把窗口关掉
        if getattr(self.app, "stop_event", None) is not None and self.app.stop_event.is_set():
            self._closing = True
            self._stop.set()
            if self._tray:
                try:
                    self._tray.remove()
                except Exception:  # noqa: BLE001
                    pass
            try:
                self.root.destroy()
            except tk.TclError:
                pass
            return
        with self._snap_lock:
            st = self._snapshot
        try:
            self._sync_users_view()
            self._render(st)
        except tk.TclError:
            return
        except Exception:  # noqa: BLE001
            pass
        if self.var_log_auto.get() and self.nb.index("current") == 3:
            self.act_refresh_logs()
        self.root.after(1000, self._tick)

    def _render(self, st):
        if not st:
            self.lbl_refresh.configure(text="v%s · 正在连接…" % VERSION)
            return
        if not st.get("ok"):
            self.lbl_refresh.configure(text="v%s · 状态获取失败: %s" % (VERSION, st.get("error")))
            return
        # 顶栏
        mon = self.app.monitor
        running = st.get("monitor_running") and not self._paused()
        self.pill_run.configure(text="● 监控中" if running else "● 已暂停",
                                fg=COL["green"] if running else COL["amber"],
                                bg="#dcfce7" if running else "#fef3c7")
        ll = st.get("llbot") or {}
        if ll.get("onebot_ok") and ll.get("login"):
            self.pill_qq.configure(text="● QQ 在线", fg=COL["green"], bg="#dcfce7")
        else:
            self.pill_qq.configure(text="● QQ 未连接", fg=COL["red"], bg="#fee2e2")

        # 直播卡片（一个 UP 一张卡，外观随状态实时更新）
        live_now = st.get("live_now") or {}
        for _mid, w in self._live_widgets.items():
            info = live_now.get(w["user"].get("name")) or {}
            if info.get("live"):
                w["dot"].configure(fg=COL["green"])
                w["state"].configure(text="开播中", fg=COL["green"])
                w["box"].configure(highlightbackground=COL["green"], highlightthickness=2)

                w["title"].configure(text=info.get("title") or "（无标题）")
                bits = []
                if info.get("area"):
                    bits.append(info["area"])
                since = info.get("since") or 0
                if since:
                    bits.append("已播 %s" % self._fmt_uptime(time.time() - since))
                w["meta"].configure(text=" · ".join(bits) or ("房间 %s" % w["user"].get("room_id")))
            elif info.get("round"):
                w["dot"].configure(fg=COL["orange"])
                w["state"].configure(text="轮播中（非直播）", fg=COL["orange"])
                w["box"].configure(highlightbackground=COL["orange"], highlightthickness=2)
                w["title"].configure(text=(info.get("title") or "（暂无标题信息）"))
                w["meta"].configure(text="房间 %s" % (w["user"].get("room_id") or "-"))
            else:
                w["dot"].configure(fg=COL["muted"])
                w["state"].configure(text="未开播", fg=COL["muted"])
                w["box"].configure(highlightbackground=COL["border"], highlightthickness=1)
                w["title"].configure(text=(info.get("title") or "（暂无标题信息）"))
                w["meta"].configure(text="房间 %s" % (w["user"].get("room_id") or "-"))

        # 内容监控
        cfg = self.app.cfg
        b = cfg.get("bilibili") or {}
        m = cfg.get("maoguai") or {}
        stats = st.get("stats") or {}
        flags = []
        flags.append("投稿 %s" % ("✓" if b.get("watch_videos", True) else "✗"))
        flags.append("动态 %s" % ("✓" if b.get("watch_dynamics", True) else "✗"))
        flags.append("毛怪帖子 %s" % ("✓" if m.get("enabled", True) else "✗"))
        self.lbl_content.configure(text="开关：%s\n上次内容检查：%s    上次开播检查：%s" % (
            "  ".join(flags), self._fmt_ts(stats.get("last_content_poll")),
            self._fmt_ts(stats.get("last_live_poll"))))

        # 概览
        ov = self.ov_labels
        ov["run"].configure(text="运行中 · 已启动 %s · PID %s" % (self._fmt_uptime(st.get("uptime_sec")),
                                                              st.get("pid")))
        if ll.get("onebot_ok"):
            lg = ll.get("login") or {}
            ov["qq"].configure(text="在线 · OneBot 就绪" + ("（本程序拉起）" if ll.get("managed_process_running") else ""))
            ov["login"].configure(text="%s（%s）" % (lg.get("nickname") or "-", lg.get("user_id") or "-"))
        else:
            ov["qq"].configure(text="未连接（点“QQ 协议端”页启动）")
            ov["login"].configure(text="—")
        ov["targets"].configure(text=st.get("targets") or "（未配置）")
        ov["poll"].configure(text="开播 %s / 内容 %s · 开播检测 %s 次" % (
            self._fmt_ts(stats.get("last_live_poll")), self._fmt_ts(stats.get("last_content_poll")),
            stats.get("live_polls", 0)))
        ov["push"].configure(text="成功 %s 次 · 失败 %s 次" % (stats.get("push_ok", 0), stats.get("push_fail", 0)))
        ov["last_push"].configure(text=self._fmt_ts(stats.get("last_push_ts")))
        api = st.get("control_api") or {}
        ov["api"].configure(text="http://%s:%s%s" % (api.get("host"), api.get("port"),
                                                     "（需 token）" if api.get("token_required") else "（本机免 token）"))
        files = st.get("files") or {}
        ov["files"].configure(text="配置 %s\n日志 %s" % (files.get("config"), files.get("logs_dir")))
        errs = stats.get("source_errors") or {}
        if errs:
            txt = "\n".join("%s: %s" % (k, (v or {}).get("error")) for k, v in errs.items())
            self.ov_errs.configure(text=txt[:400], fg=COL["red"])
        else:
            self.ov_errs.configure(text="无（所有数据源正常）", fg=COL["green"])

        # QQ 页
        q = self.qq_labels
        if ll.get("onebot_ok"):
            q["state"].configure(text="运行中（在线）", fg=COL["green"])
        elif ll.get("webui_alive"):
            q["state"].configure(text="进程在跑，但 QQ 未登录（可能需要扫码）", fg=COL["amber"])
        else:
            q["state"].configure(text="未运行", fg=COL["red"])
        lg = ll.get("login") or {}
        q["login"].configure(text="%s（%s）" % (lg.get("nickname") or "-", lg.get("user_id") or "-")
                             if ll.get("onebot_ok") else "—")
        q["webui"].configure(text=ll.get("webui_url") or "—")
        q["onebot"].configure(text=((self.app.cfg.get("push") or {}).get("onebot_http") or "—"))
        self.lbl_refresh.configure(text="v%s · 最后刷新 %s" % (VERSION, time.strftime("%H:%M:%S")))

    # ------------------------------------------------------------------ 关闭 / 退出
    def on_close(self):
        """点窗口 X：只把窗口收进右下角托盘，监控继续在后台跑；要退出请右键托盘图标 → 退出程序。"""
        if self._tray is not None:
            self.hide_to_tray()
            return
        # 托盘创建失败（极少数环境）时退回旧的三选一对话框，保证还能退出程序
        ans = messagebox.askyesnocancel(
            "关闭 %s" % APP_NAME,
            "是 = 退出程序（停止监控）\n否 = 最小化窗口，继续在后台监控\n取消 = 返回",
            parent=self.root)
        if ans is None:
            return
        if ans:
            self.quit_app()
        else:
            self.root.iconify()

    def quit_app(self):
        """真正退出：先移除托盘图标，再停监控/控制 API、停掉本程序拉起的 QQ 协议端，关窗口。"""
        if self._closing:
            return
        self._closing = True
        self._stop.set()
        LOG.info("退出程序（托盘菜单/关闭请求）")
        if self._tray:
            try:
                self._tray.remove()
            except Exception:  # noqa: BLE001
                pass
        try:
            self.app.request_shutdown()
        except Exception:  # noqa: BLE001
            pass
        try:
            self.root.destroy()
        except tk.TclError:
            pass


def run_gui(app):
    """启动图形界面（阻塞直到窗口关闭）。"""
    hide_own_console()
    enable_dpi_awareness()
    root = tk.Tk()
    try:
        # DPI 感知后 Tk 默认会按系统 DPI 放大字号，这里固定回 96dpi 基准，
        # 保持原有布局尺寸不变，只让文字按原生像素清晰渲染。
        root.tk.call("tk", "scaling", 96.0 / 72.0)
    except tk.TclError:
        pass
    shell = GuiShell(root, app)
    root.protocol("WM_DELETE_WINDOW", shell.on_close)
    try:
        root.mainloop()
    finally:
        # 无论从哪条路径退出（窗口销毁 / 外部 stop / 异常），都确保托盘图标被移除
        try:
            if shell._tray:
                shell._tray.remove()
        except Exception:  # noqa: BLE001
            pass
    return 0
