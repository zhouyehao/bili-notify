# -*- coding: utf-8 -*-
"""Windows 系统托盘图标（纯 ctypes，无第三方依赖）。

在独立线程里创建隐藏窗口 + Shell_NotifyIconW 托盘图标：
  - 左键单击 / 双击：调用 on_show（恢复主窗口）
  - 右键：弹菜单「显示主窗口」「退出程序」；选「退出程序」调用 on_quit
  - notify(title, text)：气泡提示
  - remove()：移除图标并结束托盘线程（退出前必须调用，否则托盘会残留图标）

回调（on_show / on_quit）在托盘线程里执行，只应做线程安全的操作（如往 queue 里放消息）。
"""
import ctypes
import ctypes.wintypes as wt
import os
import threading

WM_APP = 0x8000
WM_TRAY = WM_APP + 1          # 托盘图标回调消息
WM_CLOSE = 0x0010
WM_DESTROY = 0x0002
WM_NULL = 0x0000
WM_CONTEXTMENU = 0x007B
WM_LBUTTONUP = 0x0202
WM_LBUTTONDBLCLK = 0x0203
WM_RBUTTONUP = 0x0205

NIM_ADD, NIM_MODIFY, NIM_DELETE = 0, 1, 2
NIF_MESSAGE, NIF_ICON, NIF_TIP, NIF_INFO = 0x1, 0x2, 0x4, 0x10
NIIF_INFO = 0x1
MF_STRING, MF_SEPARATOR = 0x0, 0x800
TPM_RIGHTBUTTON, TPM_BOTTOMALIGN, TPM_RETURNCMD = 0x2, 0x20, 0x100
LR_LOADFROMFILE, IMAGE_ICON = 0x10, 1

ID_SHOW = 1
ID_QUIT = 2

LRESULT = ctypes.c_ssize_t


class GUID(ctypes.Structure):
    _fields_ = [
        ("Data1", wt.DWORD),
        ("Data2", wt.WORD),
        ("Data3", wt.WORD),
        ("Data4", ctypes.c_ubyte * 8),
    ]


class NOTIFYICONDATAW(ctypes.Structure):
    """Shell_NotifyIconW 用的结构体（64 位上 sizeof == 976）。"""
    _fields_ = [
        ("cbSize", wt.DWORD),
        ("hWnd", wt.HWND),
        ("uID", wt.UINT),
        ("uFlags", wt.UINT),
        ("uCallbackMessage", wt.UINT),
        ("hIcon", wt.HICON),
        ("szTip", wt.WCHAR * 128),
        ("dwState", wt.DWORD),
        ("dwStateMask", wt.DWORD),
        ("szInfo", wt.WCHAR * 256),
        ("uVersion", wt.UINT),
        ("szInfoTitle", wt.WCHAR * 64),
        ("dwInfoFlags", wt.DWORD),
        ("guidItem", GUID),
        ("hBalloonIcon", wt.HICON),
    ]


class WNDCLASSW(ctypes.Structure):
    _fields_ = [
        ("style", wt.UINT),
        ("lpfnWndProc", ctypes.c_void_p),   # 运行时填 WNDPROC 函数指针
        ("cbClsExtra", ctypes.c_int),
        ("cbWndExtra", ctypes.c_int),
        ("hInstance", wt.HINSTANCE),
        ("hIcon", wt.HICON),
        ("hCursor", wt.HANDLE),
        ("hbrBackground", wt.HBRUSH),
        ("lpszMenuName", wt.LPCWSTR),
        ("lpszClassName", wt.LPCWSTR),
    ]


WNDPROC = ctypes.WINFUNCTYPE(LRESULT, wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM)


def _setup_api():
    user32 = ctypes.windll.user32
    shell32 = ctypes.windll.shell32
    kernel32 = ctypes.windll.kernel32

    user32.DefWindowProcW.argtypes = [wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM]
    user32.DefWindowProcW.restype = LRESULT
    user32.RegisterClassW.argtypes = [ctypes.c_void_p]
    user32.RegisterClassW.restype = wt.ATOM
    user32.CreateWindowExW.argtypes = [
        wt.DWORD, wt.LPCWSTR, wt.LPCWSTR, wt.DWORD, ctypes.c_int, ctypes.c_int,
        ctypes.c_int, ctypes.c_int, wt.HWND, wt.HMENU, wt.HINSTANCE, ctypes.c_void_p]
    user32.CreateWindowExW.restype = wt.HWND
    user32.DestroyWindow.argtypes = [wt.HWND]
    user32.DestroyWindow.restype = wt.BOOL
    user32.LoadImageW.argtypes = [wt.HINSTANCE, wt.LPCWSTR, wt.UINT, ctypes.c_int, ctypes.c_int, wt.UINT]
    user32.LoadImageW.restype = wt.HANDLE
    user32.LoadIconW.argtypes = [wt.HINSTANCE, ctypes.c_void_p]
    user32.LoadIconW.restype = wt.HICON
    user32.DestroyIcon.argtypes = [wt.HICON]
    user32.DestroyIcon.restype = wt.BOOL
    user32.GetMessageW.argtypes = [ctypes.POINTER(wt.MSG), wt.HWND, wt.UINT, wt.UINT]
    user32.GetMessageW.restype = ctypes.c_int
    user32.TranslateMessage.argtypes = [ctypes.POINTER(wt.MSG)]
    user32.DispatchMessageW.argtypes = [ctypes.POINTER(wt.MSG)]
    user32.DispatchMessageW.restype = LRESULT
    user32.PostMessageW.argtypes = [wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM]
    user32.PostMessageW.restype = wt.BOOL
    user32.CreatePopupMenu.restype = wt.HMENU
    user32.AppendMenuW.argtypes = [wt.HMENU, wt.UINT, ctypes.c_size_t, wt.LPCWSTR]
    user32.AppendMenuW.restype = wt.BOOL
    user32.TrackPopupMenu.argtypes = [wt.HMENU, wt.UINT, ctypes.c_int, ctypes.c_int,
                                      ctypes.c_int, wt.HWND, ctypes.c_void_p]
    user32.TrackPopupMenu.restype = ctypes.c_int
    user32.DestroyMenu.argtypes = [wt.HMENU]
    user32.DestroyMenu.restype = wt.BOOL
    user32.SetForegroundWindow.argtypes = [wt.HWND]
    user32.SetForegroundWindow.restype = wt.BOOL
    user32.GetCursorPos.argtypes = [ctypes.POINTER(wt.POINT)]
    user32.GetCursorPos.restype = wt.BOOL
    kernel32.GetModuleHandleW.argtypes = [wt.LPCWSTR]
    kernel32.GetModuleHandleW.restype = wt.HMODULE
    shell32.Shell_NotifyIconW.argtypes = [wt.DWORD, ctypes.c_void_p]
    shell32.Shell_NotifyIconW.restype = wt.BOOL
    return user32, shell32, kernel32


class TrayIcon:
    def __init__(self, icon_path, tooltip, on_show=None, on_quit=None):
        self.icon_path = icon_path or ""
        self.tooltip = (tooltip or "LiveSub")[:127]
        self.on_show = on_show
        self.on_quit = on_quit
        self._hwnd = None
        self._hicon = None
        self._thread = None
        self._ready = threading.Event()
        self._removed = False
        self._wndproc = None
        self._cls = "BiliNotifyTray_%d_%d" % (os.getpid(), id(self) & 0xFFFF)
        self.error = ""
        self._api = None
        if os.name == "nt":
            self._api = _setup_api()

    # ------------------------------------------------------------------ 公接口
    def start(self):
        """启动托盘线程并等待图标创建完成。返回是否成功。"""
        if os.name != "nt":
            return False
        self._thread = threading.Thread(target=self._run, name="tray-icon", daemon=True)
        self._thread.start()
        self._ready.wait(5)
        return self._hwnd is not None and not self.error

    def notify(self, title, text, timeout_ms=8000):
        """气泡提示（仅在图标存在时有效，失败静默）。"""
        if not self._hwnd or self._removed or os.name != "nt":
            return False
        try:
            user32, shell32, _ = self._api
            nid = NOTIFYICONDATAW()
            nid.cbSize = ctypes.sizeof(NOTIFYICONDATAW)
            nid.hWnd = self._hwnd
            nid.uID = 1
            nid.uFlags = NIF_INFO
            nid.szInfo = (text or "")[:255]
            nid.szInfoTitle = (title or "")[:63]
            nid.dwInfoFlags = NIIF_INFO
            nid.uVersion = timeout_ms
            return bool(shell32.Shell_NotifyIconW(NIM_MODIFY, ctypes.byref(nid)))
        except Exception:  # noqa: BLE001
            return False

    def remove(self):
        """移除托盘图标并结束托盘线程（可重复调用）。"""
        if self._removed:
            return
        self._removed = True
        if os.name != "nt" or not self._hwnd:
            return
        try:
            user32, shell32, _ = self._api
            nid = NOTIFYICONDATAW()
            nid.cbSize = ctypes.sizeof(NOTIFYICONDATAW)
            nid.hWnd = self._hwnd
            nid.uID = 1
            shell32.Shell_NotifyIconW(NIM_DELETE, ctypes.byref(nid))
            user32.PostMessageW(self._hwnd, WM_CLOSE, 0, 0)
        except Exception:  # noqa: BLE001
            pass

    # ------------------------------------------------------------------ 线程内部
    def _run(self):
        user32, shell32, kernel32 = self._api
        try:
            hinst = kernel32.GetModuleHandleW(None)
            self._wndproc = WNDPROC(self._wnd_proc)
            wc = WNDCLASSW()
            wc.style = 0
            wc.lpfnWndProc = ctypes.cast(self._wndproc, ctypes.c_void_p)
            wc.cbClsExtra = 0
            wc.cbWndExtra = 0
            wc.hInstance = hinst
            wc.hIcon = 0
            wc.hCursor = 0
            wc.hbrBackground = 0
            wc.lpszMenuName = None
            wc.lpszClassName = self._cls
            user32.RegisterClassW(ctypes.byref(wc))
            hwnd = user32.CreateWindowExW(0, self._cls, self._cls, 0, 0, 0, 0, 0, None, None, hinst, None)
            if not hwnd:
                self.error = "CreateWindowExW failed"
                return
            self._hwnd = hwnd
            hicon = 0
            if self.icon_path and os.path.isfile(self.icon_path):
                hicon = user32.LoadImageW(None, self.icon_path, IMAGE_ICON, 32, 32, LR_LOADFROMFILE)
            if not hicon:
                # IDI_APPLICATION = 32512
                hicon = user32.LoadIconW(None, ctypes.c_void_p(32512))
            self._hicon = hicon
            nid = NOTIFYICONDATAW()
            nid.cbSize = ctypes.sizeof(NOTIFYICONDATAW)
            nid.hWnd = hwnd
            nid.uID = 1
            nid.uFlags = NIF_MESSAGE | NIF_ICON | NIF_TIP
            nid.uCallbackMessage = WM_TRAY
            nid.hIcon = hicon
            nid.szTip = self.tooltip
            if not shell32.Shell_NotifyIconW(NIM_ADD, ctypes.byref(nid)):
                self.error = "Shell_NotifyIconW(NIM_ADD) failed"
            msg = wt.MSG()
            while user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
                user32.TranslateMessage(ctypes.byref(msg))
                user32.DispatchMessageW(ctypes.byref(msg))
        except Exception as e:  # noqa: BLE001
            self.error = repr(e)
        finally:
            if self._hwnd and not self._removed:
                try:
                    user32, shell32, _ = self._api
                    nid = NOTIFYICONDATAW()
                    nid.cbSize = ctypes.sizeof(NOTIFYICONDATAW)
                    nid.hWnd = self._hwnd
                    nid.uID = 1
                    shell32.Shell_NotifyIconW(NIM_DELETE, ctypes.byref(nid))
                except Exception:  # noqa: BLE001
                    pass
            self._ready.set()

    def _wnd_proc(self, hwnd, msg, wparam, lparam):
        user32, _, _ = self._api
        if msg == WM_TRAY:
            ev = int(lparam) & 0xFFFF
            if ev in (WM_RBUTTONUP, WM_CONTEXTMENU):
                self._popup_menu(hwnd)
            elif ev in (WM_LBUTTONUP, WM_LBUTTONDBLCLK):
                self._fire(self.on_show)
            return 0
        if msg == WM_CLOSE:
            user32.DestroyWindow(hwnd)
            return 0
        if msg == WM_DESTROY:
            user32.PostQuitMessage(0)
            return 0
        return user32.DefWindowProcW(hwnd, msg, wparam, lparam)

    def _popup_menu(self, hwnd):
        user32, _, _ = self._api
        try:
            hmenu = user32.CreatePopupMenu()
            if not hmenu:
                return
            user32.AppendMenuW(hmenu, MF_STRING, ID_SHOW, "显示主窗口(&O)")
            user32.AppendMenuW(hmenu, MF_SEPARATOR, 0, None)
            user32.AppendMenuW(hmenu, MF_STRING, ID_QUIT, "退出程序(&X)")
            pt = wt.POINT()
            user32.GetCursorPos(ctypes.byref(pt))
            user32.SetForegroundWindow(hwnd)
            cmd = user32.TrackPopupMenu(
                hmenu, TPM_RIGHTBUTTON | TPM_BOTTOMALIGN | TPM_RETURNCMD, pt.x, pt.y, 0, hwnd, None)
            user32.PostMessageW(hwnd, WM_NULL, 0, 0)
            user32.DestroyMenu(hmenu)
            if cmd == ID_SHOW:
                self._fire(self.on_show)
            elif cmd == ID_QUIT:
                self._fire(self.on_quit)
        except Exception:  # noqa: BLE001
            pass

    @staticmethod
    def _fire(cb):
        if cb is None:
            return
        try:
            cb()
        except Exception:  # noqa: BLE001
            pass


if __name__ == "__main__":
    # 简单自测：python tray.py [icon路径]
    import sys
    import time

    print("NOTIFYICONDATAW size =", ctypes.sizeof(NOTIFYICONDATAW))
    icon = sys.argv[1] if len(sys.argv) > 1 else ""
    t = TrayIcon(icon, "Tray 自测", on_show=lambda: print("show"), on_quit=lambda: print("quit"))
    ok = t.start()
    print("start ok =", ok, "err =", t.error)
    time.sleep(1.5)
    t.notify("自测", "托盘图标已显示 5 秒")
    time.sleep(5)
    t.remove()
    print("removed")
