# -*- coding: utf-8 -*-
"""BiliNotify 主程序：监控 B 站 3 位 UP + 毛怪俱乐部 hanserLIVE → 推送到 QQ。

两种用法：
  1. 源码运行：python app.py            （直接启动常驻程序）
  2. 打包 exe：BiliMonitor.exe          （双击即可，默认子命令 run）

子命令（exe 同样支持）：
  run            常驻运行：拉起 QQ 协议端（如未运行）+ 监控循环 + 本地控制 API
  once [--dry]   只跑一轮（--dry 不发 QQ，仅打印）
  test-push      发送一条测试消息到配置的 QQ 好友/群
  status         查看运行状态（JSON）
  logs [-n 100] [--source app|monitor|llbot]
  stop           停止正在运行的实例
  probe [--mid N] 探测各数据源可达性（调试用）
  ai             输出 AI 工具清单（ai/manifest.json）

本地控制 API（默认 127.0.0.1:8790，供其他 AI Agent / 脚本调用）见 ai/manifest.json。
"""
import argparse
import copy
import json
import logging
import os
import subprocess
import sys
import threading
import time
import urllib.parse
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from logutil import setup_logging
from monitor import Monitor, load_json, save_json, clip
from notify import Notifier, onebot_call
import multiview
from paths import APP_NAME, BASE_DIR, BUNDLE_DIR, CONFIG_FILE, LOG_DIR, STATE_FILE, VERSION

LOG = logging.getLogger("app")

# 单实例互斥锁句柄（Windows 命名互斥体；进程存活期间必须保持引用，不能释放）
_SINGLE_LOCK_HANDLE = None


def _single_instance_lock():
    """尝试取得本数据目录的单实例锁。成功返回 True（并保持锁直到进程退出），已有实例在运行返回 False。

    非 Windows 或取锁异常时一律返回 True（不阻塞正常启动）。
    """
    global _SINGLE_LOCK_HANDLE
    if _SINGLE_LOCK_HANDLE is not None:
        return True
    if os.name != "nt":
        return True
    try:
        import ctypes
        import hashlib
        tag = hashlib.sha1(BASE_DIR.lower().encode("utf-8", "replace")).hexdigest()[:12]
        name = "Local\\BiliNotify-Single-%s" % tag
        k32 = ctypes.windll.kernel32
        k32.SetLastError(0)
        handle = k32.CreateMutexW(None, False, name)
        err = k32.GetLastError()
        if not handle:
            return True
        if err == 183:  # ERROR_ALREADY_EXISTS：已有实例持有同名互斥体
            k32.CloseHandle(handle)
            return False
        _SINGLE_LOCK_HANDLE = handle
        return True
    except Exception:  # noqa: BLE001
        return True


def _request_show_existing(cfg):
    """请求已运行的实例把主窗口显示出来（POST /show）。成功返回 True。"""
    try:
        res = _api_request(cfg, "POST", "/show", timeout=5)
        return bool(isinstance(res, dict) and res.get("ok"))
    except Exception:  # noqa: BLE001
        return False

# 打包为无控制台（--windowed）时 sys.stdout / sys.stderr 为 None，这里兜底成空设备，
# 避免任何 print() 调用在无控制台模式下报错。
if sys.stdout is None:
    sys.stdout = open(os.devnull, "w", encoding="utf-8")
if sys.stderr is None:
    sys.stderr = open(os.devnull, "w", encoding="utf-8")


def _fix_stdio_encoding():
    """非交互（管道/重定向）输出统一 UTF-8，避免 Windows 默认 GBK 导致 JSON/日志乱码。"""
    for stream in (sys.stdout, sys.stderr):
        try:
            if stream is not None and not stream.isatty():
                stream.reconfigure(encoding="utf-8", errors="replace")
        except Exception:  # noqa: BLE001
            pass


_fix_stdio_encoding()


# ======================================================================
# 配置
# ======================================================================
def config_path():
    return CONFIG_FILE


def load_config(required=True):
    p = config_path()
    cfg = load_json(p, None)
    if not isinstance(cfg, dict):
        if required:
            print("缺少或无法解析配置文件: %s" % p)
            print("请把 config.example.json 复制为 config.json 并填入你的 QQ / OneBot 配置。")
        return None
    return cfg


def deep_merge(base, patch):
    out = dict(base)
    for k, v in (patch or {}).items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = deep_merge(out[k], v)
        else:
            out[k] = copy.deepcopy(v)
    return out


def validate_config(cfg):
    probs = []
    if not isinstance(cfg, dict):
        return ["配置必须是 JSON 对象"]
    users = ((cfg.get("bilibili") or {}).get("users")) or []
    if not isinstance(users, list) or not users:
        probs.append("bilibili.users 不能为空")
    else:
        for u in users:
            if not isinstance(u, dict) or "mid" not in u or "name" not in u:
                probs.append("bilibili.users 每项需要 name 和 mid")
                break
    if not isinstance(cfg.get("push"), dict):
        probs.append("push 必须是对象")
    if not isinstance(cfg.get("maoguai"), dict):
        probs.append("maoguai 必须是对象")
    return probs


# ======================================================================
# QQ 协议端（LLBot）管理
# ======================================================================
class LLBotManager:
    def __init__(self, cfg, base_dir, log_dir):
        self.base_dir = base_dir
        self.log_dir = log_dir
        self.proc = None
        self.lock = threading.RLock()
        self.update_cfg(cfg)

    def update_cfg(self, cfg):
        q = cfg.get("qqbot") or {}
        self.enabled = bool(q.get("enabled", True))
        d = (q.get("dir") or "").strip()
        if d and not os.path.isabs(d):
            d = os.path.normpath(os.path.join(self.base_dir, d))
        self.dir = d
        self.webui = (q.get("webui_http") or "").rstrip("/")
        self.cfg_account = str(q.get("account") or "")
        self.push = cfg.get("push") or {}

    def onebot_info(self, timeout=4):
        base = (self.push.get("onebot_http") or "").rstrip("/")
        if not base:
            return False, "未配置 push.onebot_http"
        return onebot_call(base, self.push.get("access_token") or "", "get_login_info", {}, timeout=timeout)

    def onebot_alive(self):
        ok, data = self.onebot_info(timeout=3)
        return bool(ok and isinstance(data, dict) and data.get("user_id"))

    def webui_alive(self):
        if not self.webui:
            return False
        try:
            with urllib.request.urlopen(self.webui + "/", timeout=3) as r:
                return 200 <= r.status < 500
        except Exception:  # noqa: BLE001
            return False

    def set_auto_login(self, uin):
        """写入 LLBot 插件配置的 autoLoginUin（下次启动 LLBot 生效）。"""
        p = os.path.join(self.dir, "bin", "llbot", "data", "instances", "default", "plugins.json") if self.dir else ""
        if not p or not os.path.isfile(p):
            return False, "未找到 LLBot 配置: %s" % p
        try:
            d = load_json(p, {})
            changed = False
            for e in d.get("entries") or []:
                if e.get("name") == "@luckylillia-dev/plugin-nt-protocol":
                    e.setdefault("config", {})["autoLoginUin"] = str(uin)
                    changed = True
            if not changed:
                return False, "plugins.json 中没有 nt-protocol 插件"
            tmp = p + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(d, f, ensure_ascii=False, indent=2)
            os.replace(tmp, p)
            return True, "已写入 LLBot（重启 QQ 协议端后生效）"
        except Exception as e:  # noqa: BLE001
            return False, repr(e)

    def qrcode_info(self):
        """LLBot 扫码登录二维码文件（登录过期时供人工扫码）。"""
        if not self.dir:
            return None
        p = os.path.join(self.dir, "bin", "llbot", "data", "instances", "default", "plugin-data",
                         "@luckylillia-dev+plugin-nt-protocol", "shared", "temp", "login-qrcode.png")
        if os.path.isfile(p):
            return {"path": p, "mtime": int(os.path.getmtime(p)),
                    "fresh": (time.time() - os.path.getmtime(p)) < 300}
        return None

    def start(self, wait=75):
        with self.lock:
            if self.onebot_alive():
                return {"started": False, "reason": "already_running"}
            if not self.enabled:
                return {"started": False, "reason": "disabled_in_config"}
            script = os.path.join(self.dir, "LuckyLillia.cmd") if self.dir else ""
            if not script or not os.path.isfile(script):
                LOG.error("QQ 协议端目录无效（缺少 LuckyLillia.cmd）: %s", self.dir)
                return {"started": False, "reason": "llbot_dir_not_found", "dir": self.dir}
            os.makedirs(self.log_dir, exist_ok=True)
            log_path = os.path.join(self.log_dir, "llbot.log")
            try:
                f = open(log_path, "ab")
                flags = (getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
                         | getattr(subprocess, "CREATE_NO_WINDOW", 0))
                self.proc = subprocess.Popen(["cmd", "/c", "LuckyLillia.cmd"], cwd=self.dir,
                                             stdin=subprocess.DEVNULL, stdout=f, stderr=subprocess.STDOUT,
                                             creationflags=flags)
                f.close()
                LOG.info("正在启动 QQ 协议端 LLBot（pid=%s），日志: %s", self.proc.pid, log_path)
            except Exception as e:  # noqa: BLE001
                LOG.exception("启动 LLBot 失败: %r", e)
                return {"started": False, "reason": "spawn_failed", "error": repr(e)}
            deadline = time.time() + wait
            while time.time() < deadline:
                time.sleep(1.5)
                if self.onebot_alive():
                    LOG.info("QQ 协议端已就绪，OneBot HTTP 可用")
                    return {"started": True, "pid": self.proc.pid}
                if self.proc.poll() is not None and not self.onebot_alive():
                    LOG.error("LLBot 进程提前退出，退出码 %s，查看 %s", self.proc.poll(), log_path)
                    return {"started": False, "reason": "exited", "code": self.proc.poll(), "log": log_path}
            qr = self.qrcode_info()
            hint = ("可能需要重新扫码登录，二维码: %s" % qr["path"]) if qr else "请查看 llbot.log"
            LOG.warning("等待 QQ 协议端就绪超时（%ss），%s", wait, hint)
            return {"started": False, "reason": "timeout", "hint": hint}

    def stop(self, wait=8):
        with self.lock:
            if not self.proc or self.proc.poll() is not None:
                return {"stopped": False, "reason": "not_managed_by_this_app"}
            pid = self.proc.pid
            try:
                subprocess.run(["taskkill", "/PID", str(pid), "/T", "/F"], capture_output=True, timeout=15,
                               creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            except Exception as e:  # noqa: BLE001
                LOG.warning("停止 LLBot 失败: %r", e)
                return {"stopped": False, "reason": "kill_failed", "error": repr(e)}
            deadline = time.time() + wait
            while time.time() < deadline and self.proc.poll() is None:
                time.sleep(0.5)
            self.proc = None
            LOG.info("已停止本程序拉起的 QQ 协议端")
            return {"stopped": True}

    def status(self):
        ok, data = self.onebot_info()
        qr = self.qrcode_info()
        return {
            "enabled": self.enabled,
            "dir": self.dir,
            "configured_account": (self.cfg_account if hasattr(self, "cfg_account") else "") or "",
            "managed_process_running": bool(self.proc and self.proc.poll() is None),
            "webui_alive": self.webui_alive(),
            "webui_url": self.webui or None,
            "onebot_ok": bool(ok),
            "login": data if ok else None,
            "onebot_error": None if ok else data,
            "qrcode": qr if qr and qr.get("fresh") else None,
        }


# ======================================================================
# App：整合 Monitor + LLBot + 控制 API
# ======================================================================
class App:
    def __init__(self, cfg, dry_run=False):
        self.cfg = cfg
        self.started_at = time.time()
        self.stop_event = threading.Event()
        self.monitor = Monitor(cfg, dry_run=dry_run, state_file=STATE_FILE)
        self.llbot = LLBotManager(cfg, BASE_DIR, LOG_DIR)
        self.http_server = None
        self._poll_lock = threading.Lock()
        self._cfg_lock = threading.Lock()
        self.show_event = threading.Event()  # 外部（再次双击/API /show）请求把窗口提到前台

    def request_show(self):
        """请图形界面把主窗口显示出来（线程安全，由 GUI 主线程轮询消费）。"""
        self.show_event.set()

    # ---- 状态 ----
    def status(self):
        s = self.monitor.summary()
        return {
            "ok": True,
            "app": APP_NAME,
            "version": VERSION,
            "pid": os.getpid(),
            "started_at": int(self.started_at),
            "uptime_sec": int(time.time() - self.started_at),
            "dry_run": self.monitor.dry_run,
            "monitor_running": s["running"],
            "targets": s["targets"],
            "live_now": s["live_now"],
            "stats": s["stats"],
            "state_updated_at": s["updated_at"],
            "llbot": self.llbot.status(),
            "control_api": {
                "host": (self.cfg.get("control") or {}).get("host", "127.0.0.1"),
                "port": (self.cfg.get("control") or {}).get("port", 8790),
                "token_required": bool((self.cfg.get("control") or {}).get("token")),
            },
            "files": {
                "config": config_path(),
                "state": STATE_FILE,
                "logs_dir": LOG_DIR,
            },
        }

    def manifest(self):
        for base in (BUNDLE_DIR, BASE_DIR):
            p = os.path.join(base, "ai", "manifest.json")
            if os.path.isfile(p):
                m = load_json(p, {})
                ctl = self.cfg.get("control") or {}
                m["base_url"] = "http://%s:%s" % (ctl.get("host", "127.0.0.1"), ctl.get("port", 8790))
                m["version"] = VERSION
                return m
        return {"name": APP_NAME, "version": VERSION, "tools": []}

    # ---- 配置 ----
    def patch_config(self, patch):
        if not isinstance(patch, dict):
            return 400, {"ok": False, "error": "请求体必须是 JSON 对象（部分配置）"}
        with self._cfg_lock:
            new_cfg = deep_merge(self.cfg, patch)
            probs = validate_config(new_cfg)
            if probs:
                return 400, {"ok": False, "error": "; ".join(probs)}
            tmp = config_path() + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(new_cfg, f, ensure_ascii=False, indent=2)
            os.replace(tmp, config_path())
            self.cfg = new_cfg
            self.monitor.apply_config(new_cfg)
            self.llbot.update_cfg(new_cfg)
        return 200, {"ok": True, "config": new_cfg}

    # ---- 动作 ----
    def test_push(self, text=None):
        text = text or "【测试】B站监控推送链路已连通，收到这条说明 QQ 推送可用。"
        mon = self.monitor
        old_dry = mon.notifier.dry_run
        mon.notifier.dry_run = False
        try:
            errs = mon.notifier.send_text(text)
        finally:
            mon.notifier.dry_run = old_dry
        mon.stats["last_push_ts"] = int(time.time())
        if errs:
            mon.stats["push_fail"] += 1
            LOG.error("测试推送失败: %s", "; ".join(errs))
            return 502, {"ok": False, "errors": errs, "targets": mon.notifier.targets_desc()}
        mon.stats["push_ok"] += 1
        LOG.info("测试推送成功 -> %s", mon.notifier.targets_desc())
        return 200, {"ok": True, "targets": mon.notifier.targets_desc(), "text": text}

    def poll(self, include_content=True):
        if not self._poll_lock.acquire(blocking=False):
            return 409, {"ok": False, "error": "已有轮询在执行，请稍后再试"}
        try:
            LOG.info("手动触发轮询（content=%s）", include_content)
            return 200, {"ok": True, "result": self.monitor.poll_now(include_content=include_content)}
        finally:
            self._poll_lock.release()

    def reset_baseline(self):
        return 200, {"ok": True, "result": self.monitor.reset_baseline()}

    def probe(self, mid=None, maoguai_uid=None):
        """探测各数据源实时可达性，返回样例，供排障/AI 调用。"""
        from sources import fetch_dynamics, fetch_live, fetch_maoguai, fetch_videos
        cfg = self.cfg
        u = None
        for x in (cfg.get("bilibili") or {}).get("users") or []:
            if mid is None or int(x.get("mid")) == int(mid):
                u = x
                break
        out = {"ts": int(time.time()), "bilibili": {}, "maoguai": {}}
        if u:
            m, n = str(u["mid"]), u["name"]
            live = fetch_live(m)
            out["bilibili"] = {
                "name": n, "mid": u["mid"],
                "live": live,
                "videos": _probe_sample(fetch_videos(m), 3),
                "dynamics": _probe_sample(fetch_dynamics(m), 3),
            }
        muid = maoguai_uid if maoguai_uid is not None else (cfg.get("maoguai") or {}).get("uid", 1)
        out["maoguai"] = {"uid": muid, "posts": _probe_sample(fetch_maoguai(muid, size=5), 3)}
        return 200, {"ok": True, "result": out}

    def read_logs(self, source="app", lines=100):
        lines = max(1, min(int(lines or 100), 2000))
        name = {"app": "app.log", "monitor": "monitor.log", "llbot": "llbot.log"}.get(source or "app")
        if not name:
            return 400, {"ok": False, "error": "source 只能是 app / monitor / llbot"}
        p = os.path.join(LOG_DIR, name)
        if not os.path.isfile(p):
            return 200, {"ok": True, "source": source, "file": p, "lines": [], "note": "日志文件尚不存在"}
        with open(p, "r", encoding="utf-8", errors="replace") as f:
            buf = f.readlines()[-lines:]
        return 200, {"ok": True, "source": source, "file": p, "lines": [x.rstrip("\n") for x in buf]}

    def request_shutdown(self):
        LOG.info("收到停止请求，准备退出")
        self.stop_event.set()
        srv = self.http_server
        if srv:
            threading.Thread(target=srv.shutdown, daemon=True).start()


def _probe_sample(res, n):
    if isinstance(res, dict) and "error" in res:
        return {"ok": False, "error": res["error"]}
    arr = res or []
    return {"ok": True, "count": len(arr), "sample": arr[:n]}


# ======================================================================
# 控制 API（供 AI Agent / 脚本）
# ======================================================================
class ControlHandler(BaseHTTPRequestHandler):
    server_version = "BiliNotify/%s" % VERSION

    def log_message(self, fmt, *args):  # noqa: A003
        LOG.info("API %s", fmt % args)

    # -- helpers --
    def _app(self):
        return self.server.app  # type: ignore[attr-defined]

    def _auth_ok(self):
        srv = self.server
        token = getattr(srv, "api_token", "") or ""
        if not token:
            return True
        got = self.headers.get("X-API-Token") or ""
        if not got:
            q = urllib.parse.urlparse(self.path).query
            got = (urllib.parse.parse_qs(q).get("token") or [""])[0]
        return got == token

    def _body(self):
        try:
            n = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            n = 0
        raw = self.rfile.read(n) if n else b""
        if not raw:
            return {}
        try:
            return json.loads(raw.decode("utf-8"))
        except Exception:  # noqa: BLE001
            return None

    def _serve_web(self, rel):
        """返回 web 目录下的静态文件（HTML/JS）。"""
        data = multiview.read_web_file(rel)
        if data is None:
            return self._send(404, {"ok": False, "error": "文件不存在: %s" % rel})
        try:
            self.send_response(200)
            self.send_header("Content-Type", multiview.content_type_for(rel))
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(data)
        except Exception:  # noqa: BLE001
            pass
        return None

    def _send(self, code, obj):
        data = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        try:
            self.wfile.write(data)
        except Exception:  # noqa: BLE001
            pass

    def _dispatch(self, method):
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path.rstrip("/") or "/"
        qs = urllib.parse.parse_qs(parsed.query)
        if not self._auth_ok():
            return self._send(401, {"ok": False, "error": "需要 X-API-Token 或 ?token=xxx"})
        app = self._app()
        try:
            if method == "GET":
                if path == "/" or path == "/health":
                    return self._send(200, {"ok": True, "app": APP_NAME, "version": VERSION})
                if path == "/ai/manifest":
                    return self._send(200, app.manifest())
                if path == "/status":
                    return self._send(200, app.status())
                if path == "/config":
                    return self._send(200, {"ok": True, "config": app.cfg})
                if path == "/state":
                    return self._send(200, {"ok": True, "state": app.monitor.snapshot_state()})
                if path == "/logs":
                    code, obj = app.read_logs((qs.get("source") or ["app"])[0], (qs.get("lines") or ["100"])[0])
                    return self._send(code, obj)
                if path == "/probe":
                    mid = (qs.get("mid") or [None])[0]
                    return self._send(*app.probe(int(mid) if mid else None))
                if path == "/qqbot/status":
                    return self._send(200, {"ok": True, "llbot": app.llbot.status()})
                if path in ("/multiview", "/multiview/index.html"):
                    return self._serve_web("multiview.html")
                if path.startswith("/multiview/static/"):
                    return self._serve_web(path[len("/multiview/static/"):])
                if path == "/multiview/rooms":
                    tok = (qs.get("token") or [""])[0] or (getattr(self.server, "api_token", "") or "")
                    return self._send(200, {"ok": True, "rooms": multiview.rooms(app, tok)})
                if path == "/multiview/stream":
                    rid = (qs.get("room_id") or ["0"])[0]
                    tok = (qs.get("token") or [""])[0] or (getattr(self.server, "api_token", "") or "")
                    return self._send(200, multiview.stream_info(rid, tok))
                if path == "/multiview/proxy":
                    u = (qs.get("u") or [""])[0]
                    rid = (qs.get("rid") or [""])[0]
                    return multiview.proxy_stream(self, u, rid)
                return self._send(404, {"ok": False, "error": "未知路径: %s" % path})

            if method in ("POST", "PATCH"):
                body = self._body()
                if body is None:
                    return self._send(400, {"ok": False, "error": "请求体必须是合法 JSON"})
                if path == "/config":
                    patch = body.get("config") if isinstance(body, dict) and "config" in body else body
                    return self._send(*app.patch_config(patch))
                if path == "/test-push":
                    return self._send(*app.test_push(body.get("text") if isinstance(body, dict) else None))
                if path == "/poll":
                    include = bool(body.get("content", True)) if isinstance(body, dict) else True
                    return self._send(*app.poll(include))
                if path == "/baseline/reset":
                    return self._send(*app.reset_baseline())
                if path == "/probe":
                    pm = body.get("mid") if isinstance(body, dict) else None
                    pu = body.get("maoguai_uid") if isinstance(body, dict) else None
                    return self._send(*app.probe(pm, pu))
                if path == "/qqbot/start":
                    res = app.llbot.start(wait=int((body or {}).get("wait", 75)) if isinstance(body, dict) else 75)
                    return self._send(200 if res.get("started") or res.get("reason") == "already_running" else 500,
                                      {"ok": bool(res.get("started") or res.get("reason") == "already_running"),
                                       "result": res})
                if path == "/qqbot/stop":
                    res = app.llbot.stop()
                    return self._send(200, {"ok": True, "result": res})
                if path == "/show":
                    app.request_show()
                    return self._send(200, {"ok": True, "message": "已请求显示主窗口"})
                if path == "/shutdown":
                    self._send(200, {"ok": True, "message": "正在退出"})
                    app.request_shutdown()
                    return None
                return self._send(404, {"ok": False, "error": "未知路径: %s" % path})

            return self._send(405, {"ok": False, "error": "不支持的方法 %s" % method})
        except Exception as e:  # noqa: BLE001
            LOG.exception("API 处理异常 %s %s: %r", method, path, e)
            return self._send(500, {"ok": False, "error": repr(e)})

    def do_GET(self):  # noqa: N802
        self._dispatch("GET")

    def do_POST(self):  # noqa: N802
        self._dispatch("POST")

    def do_PATCH(self):  # noqa: N802
        self._dispatch("PATCH")


class _ControlServer(ThreadingHTTPServer):
    """控制 API 服务器。

    Windows 上 HTTPServer 默认 allow_reuse_address=True 会带 SO_REUSEADDR，
    导致第二个实例也能绑定同一端口而不报错（多实例同时跑、抢着收请求）。
    这里在 Windows 关闭端口复用，确保端口只能被一个实例占用（多一层保险，
    主防线是启动时的单实例互斥锁）。
    """
    allow_reuse_address = (os.name != "nt")
    daemon_threads = True


def start_control_server(app):
    ctl = app.cfg.get("control") or {}
    host = ctl.get("host") or "127.0.0.1"
    port = int(ctl.get("port") or 8790)
    srv = _ControlServer((host, port), ControlHandler)
    srv.daemon_threads = True
    srv.app = app          # type: ignore[attr-defined]
    srv.api_token = ctl.get("token") or ""  # type: ignore[attr-defined]
    app.http_server = srv
    t = threading.Thread(target=srv.serve_forever, name="control-api", daemon=True)
    t.start()
    LOG.info("控制 API 已启动: http://%s:%s （AI 工具清单: /ai/manifest）", host, port)
    return srv



# ======================================================================
# 交互式控制台 & 配置向导
# ======================================================================
HELP_TEXT = """可用指令（直接输入后回车）：
  status                  查看运行状态（直播/推送计数/QQ 登录）
  targets                 查看当前推送目标
  friend add <QQ>         添加推送好友        friend del <QQ>   移除
  group add <群号>        添加推送群          group del <群号>  移除
  freq                    查看检查频率
  freq live <秒>          修改开播/下播检查间隔
  freq content <秒>       修改投稿/动态/毛怪帖子检查间隔
  users                   查看监控的 UP 主列表
  user add <名称> <mid> [room_id]  添加 UP 主
  user del <mid>          移除 UP 主
  maoguai <uid>           修改毛怪俱乐部监控 uid
  qq status|start|stop    查看 / 启动 / 停止 QQ 协议端
  qq account <QQ号>       设置自动登录的 QQ 小号（重启协议端生效）
  test [文字]             发送一条测试消息到所有推送目标
  poll                    立即触发一轮检查（后台执行）
  logs [app|monitor|llbot] [行数]
  reset                   清空去重状态，下轮重建基线（不会补推历史）
  config                  打印当前配置 JSON
  setup                   进入配置向导（问答式修改常用项）
  exit                    停止程序并退出
"""


def _parse_ints(text):
    out = []
    for piece in (text or "").replace("，", ",").replace(" ", ",").split(","):
        piece = piece.strip()
        if not piece:
            continue
        try:
            out.append(int(piece))
        except ValueError:
            print("  忽略无效数字: %s" % piece)
    return out


def wizard(app=None):
    """问答式配置向导。app 不为 None 时热生效并落盘；否则直接写 config.json。"""
    cfg = app.cfg if app else (load_config(required=False) or load_json(os.path.join(BASE_DIR, "config.example.json"), {}) or {})
    push = cfg.get("push") or {}
    qq = cfg.get("qqbot") or {}
    print("\n================ BiliNotify 配置向导 ================")
    print("直接回车 = 保持当前值。")
    s = input("1) 推送好友 QQ（多个用逗号分隔，当前 %s）: " % (push.get("private_targets") or "无")).strip()
    if s:
        push["private_targets"] = _parse_ints(s)
    s = input("2) 推送 QQ 群号（多个用逗号分隔，当前 %s）: " % (push.get("group_targets") or "无")).strip()
    if s:
        push["group_targets"] = _parse_ints(s)
    s = input("3) 机器人小号 QQ（仅用于显示核对，当前 %s）: " % (qq.get("account") or "未设置")).strip()
    if s:
        qq["account"] = "".join(ch for ch in s if ch.isdigit())
    cur_live = cfg.get("interval_live", 40)
    s = input("4) 开播/下播检查间隔（秒，当前 %s）: " % cur_live).strip()
    if s.isdigit():
        cfg["interval_live"] = max(10, int(s))
    cur_content = cfg.get("interval_content", 60)
    s = input("5) 投稿/动态/帖子检查间隔（秒，当前 %s）: " % cur_content).strip()
    if s.isdigit():
        cfg["interval_content"] = max(30, int(s))
    patch = {"push": {"private_targets": push.get("private_targets") or [],
                      "group_targets": push.get("group_targets") or []},
             "qqbot": {"account": qq.get("account") or ""},
             "interval_live": cfg.get("interval_live", 40),
             "interval_content": cfg.get("interval_content", 60)}
    if app:
        code, obj = app.patch_config(patch)
        if not obj.get("ok"):
            print("保存失败:", obj.get("error"))
            return
        if patch["qqbot"]["account"]:
            ok, msg = app.llbot.set_auto_login(patch["qqbot"]["account"])
            print("自动登录小号: %s" % msg)
    else:
        new_cfg = deep_merge(cfg, patch)
        if not os.path.exists(config_path()):
            print("提示：config.json 不存在，将按向导新建。")
        with open(config_path(), "w", encoding="utf-8") as f:
            json.dump(new_cfg, f, ensure_ascii=False, indent=2)
        print("配置已保存到:", config_path())
        if patch["qqbot"]["account"]:
            mgr = LLBotManager(new_cfg, BASE_DIR, LOG_DIR)
            ok, msg = mgr.set_auto_login(patch["qqbot"]["account"])
            print("自动登录小号: %s" % msg)
    print("当前设置：推送好友 %s | 推送群 %s | 开播检查 %ss | 内容检查 %ss"
          % (patch["push"]["private_targets"], patch["push"]["group_targets"],
             patch["interval_live"], patch["interval_content"]))
    if input("8) 是否立即发送一条测试消息到上述目标？[y/N]: ").strip().lower() in ("y", "yes", "是"):
        if app:
            code, obj = app.test_push()
            print("测试消息:", "已发送" if obj.get("ok") else ("失败: %s" % obj.get("errors") or obj.get("error")))
        else:
            nf = Notifier(push)
            nf.dry_run = False
            errs = nf.send_text("【测试】B站监控推送链路已连通，收到这条说明 QQ 推送可用。")
            print("测试消息:", "已发送" if not errs else ("失败: %s" % "; ".join(errs)))
    print("向导完成。\n")


class InteractiveShell(threading.Thread):
    """常驻模式下的交互式命令窗口（读标准输入，daemon 线程）。"""

    def __init__(self, app):
        super().__init__(name="interactive-shell", daemon=True)
        self.app = app

    def run(self):
        print("\n" + HELP_TEXT, flush=True)
        while not self.app.stop_event.is_set():
            try:
                line = input("\nBiliNotify> ").strip()
            except (EOFError, KeyboardInterrupt):
                print()
                break
            if not line:
                continue
            try:
                if not self.handle(line):
                    break
            except Exception as e:  # noqa: BLE001
                LOG.exception("交互指令异常: %r", e)
                print("  指令执行出错: %r" % e)

    def _print_status(self):
        st = self.app.status()
        lg = st.get("llbot") or {}
        login = lg.get("login") or {}
        print("  运行中: %s | 运行时长: %ds | 推送目标: %s" % (
            st.get("monitor_running"), st.get("uptime_sec"), st.get("targets")))
        cfg = self.app.cfg
        acct = (cfg.get("qqbot") or {}).get("account") or ""
        if lg.get("onebot_ok"):
            line = "  QQ 小号: %s（%s）在线" % (login.get("user_id"), login.get("nickname"))
            if acct and str(login.get("user_id")) != str(acct):
                line += "  ⚠ 与配置的小号 %s 不一致" % acct
            print(line)
        else:
            print("  QQ 协议端未在线: %s" % (lg.get("onebot_error") or "未连接"))
        for name, info in (st.get("live_now") or {}).items():
            print("  %-8s %s" % (name, ("直播中：" + info.get("title", "")) if info.get("live") else "未开播"))
        stats = st.get("stats") or {}
        print("  轮询: 直播 %s 次 / 内容 %s 次 | 推送成功 %s 失败 %s | 最近直播检查 %s" % (
            stats.get("live_polls", 0), stats.get("content_polls", 0),
            stats.get("push_ok", 0), stats.get("push_fail", 0),
            time.strftime("%H:%M:%S", time.localtime(stats.get("last_live_poll") or 0)) if stats.get("last_live_poll") else "尚未完成"))
        errs = stats.get("source_errors") or {}
        if errs:
            print("  最近数据源错误:")
            for k, v in errs.items():
                print("    - %s: %s" % (k, v.get("error")))

    def handle(self, line):
        p = line.split()
        c = p[0].lower()
        cfg = self.app.cfg

        if c in ("help", "?", "h"):
            print(HELP_TEXT)
        elif c == "status":
            self._print_status()
        elif c == "targets":
            print("  好友:", (cfg.get("push") or {}).get("private_targets") or [])
            print("  群  :", (cfg.get("push") or {}).get("group_targets") or [])
        elif c in ("friend", "group"):
            self._target_cmd(c, p[1:])
        elif c in ("add", "del") and len(p) >= 3 and p[1].lower() in ("friend", "group"):
            self._target_cmd(p[1].lower(), [c] + p[2:])
        elif c == "freq":
            if len(p) == 1:
                print("  开播检查间隔: %ss  内容检查间隔: %ss" % (cfg.get("interval_live", 40), cfg.get("interval_content", 60)))
            elif len(p) >= 3 and p[1].lower() in ("live", "content") and p[2].isdigit():
                key = "interval_live" if p[1].lower() == "live" else "interval_content"
                val = max(10 if key == "interval_live" else 30, int(p[2]))
                self._patch({key: val}, "已设置 %s = %ss" % (key, val))
            else:
                print("  用法: freq live <秒> | freq content <秒>")
        elif c == "users":
            for u in (cfg.get("bilibili") or {}).get("users") or []:
                print("  - %s  mid=%s  room=%s" % (u.get("name"), u.get("mid"), u.get("room_id", "-")))
        elif c == "user":
            self._user_cmd(p[1:])
        elif c == "maoguai":
            if len(p) >= 2 and p[1].isdigit():
                self._patch({"maoguai": {"uid": int(p[1])}}, "毛怪监控 uid = %s" % p[1])
            else:
                print("  当前毛怪监控:", cfg.get("maoguai"))
        elif c == "qq":
            self._qq_cmd(p[1:])
        elif c == "test":
            text = line[len(p[0]):].strip() or None
            code, obj = self.app.test_push(text)
            print("  测试消息:", "已发送 -> %s" % obj.get("targets") if obj.get("ok") else "失败: %s" % obj.get("errors", obj.get("error")))
        elif c == "poll":
            self.app.monitor.request_poll(content=True)
            print("  已触发一轮检查（后台进行，稍后用 status / logs 查看）")
        elif c == "logs":
            source = p[1] if len(p) >= 2 and p[1] in ("app", "monitor", "llbot") else "app"
            n = int(p[2]) if len(p) >= 3 and p[2].isdigit() else 20
            _, obj = self.app.read_logs(source, n)
            print("  [%s] %s" % (source, obj.get("file")))
            for ln in obj.get("lines") or []:
                print("  " + ln)
        elif c == "reset":
            self.app.reset_baseline()
            print("  已清空去重状态，下轮只建基线不推历史。")
        elif c == "config":
            print(json.dumps(cfg, ensure_ascii=False, indent=2))
        elif c == "setup":
            wizard(self.app)
        elif c in ("exit", "quit"):
            print("  正在停止程序 ...")
            self.app.request_shutdown()
            return False
        else:
            print("  未知指令: %s（输入 help 查看可用指令）" % c)
        return True

    def _patch(self, patch, ok_msg):
        code, obj = self.app.patch_config(patch)
        if obj.get("ok"):
            print("  ✓ " + ok_msg)
        else:
            print("  失败:", obj.get("error"))

    def _target_cmd(self, kind, rest):
        key = "private_targets" if kind == "friend" else "group_targets"
        label = "好友" if kind == "friend" else "群"
        if len(rest) < 2 or rest[0].lower() not in ("add", "del") or not rest[1].isdigit():
            print("  用法: %s add|del <%s号>" % (kind, "QQ" if kind == "friend" else "群"))
            return
        op, num = rest[0].lower(), int(rest[1])
        cur = list((self.app.cfg.get("push") or {}).get(key) or [])
        if op == "add":
            if num in cur:
                print("  已在列表中:", num)
                return
            cur.append(num)
        else:
            if num not in cur:
                print("  不在列表中:", num)
                return
            cur.remove(num)
        self._patch({"push": {key: cur}}, "推送%s %s %s，当前: %s" % (label, num, "已添加" if op == "add" else "已移除", cur))

    def _user_cmd(self, rest):
        if not rest:
            print("  用法: user add <名称> <mid> [room_id] | user del <mid>")
            return
        op = rest[0].lower()
        users = list((self.app.cfg.get("bilibili") or {}).get("users") or [])
        if op == "add" and len(rest) >= 3 and rest[2].isdigit():
            name, mid = rest[1], int(rest[2])
            if any(int(u.get("mid", 0)) == mid for u in users):
                print("  已存在 mid =", mid)
                return
            item = {"name": name, "mid": mid}
            if len(rest) >= 4 and rest[3].isdigit():
                item["room_id"] = int(rest[3])
            users.append(item)
            self._patch({"bilibili": {"users": users}}, "已添加 UP: %s(%s)" % (name, mid))
        elif op == "del" and len(rest) >= 2 and rest[1].isdigit():
            mid = int(rest[1])
            left = [u for u in users if int(u.get("mid", 0)) != mid]
            if len(left) == len(users):
                print("  未找到 mid =", mid)
                return
            self._patch({"bilibili": {"users": left}}, "已移除 UP mid = %s，当前 %d 位" % (mid, len(left)))
        else:
            print("  用法: user add <名称> <mid> [room_id] | user del <mid>")

    def _qq_cmd(self, rest):
        sub = rest[0].lower() if rest else "status"
        if sub == "status":
            print("  " + json.dumps(self.app.llbot.status(), ensure_ascii=False, indent=2))
        elif sub == "start":
            print("  正在启动 QQ 协议端（最长等待 75 秒）...")
            res = self.app.llbot.start()
            print("  " + json.dumps(res, ensure_ascii=False))
        elif sub == "stop":
            print("  " + json.dumps(self.app.llbot.stop(), ensure_ascii=False))
        elif sub == "account" and len(rest) >= 2 and rest[1].isdigit():
            uin = rest[1]
            self._patch({"qqbot": {"account": uin}}, "机器人小号记录为 %s" % uin)
            ok, msg = self.app.llbot.set_auto_login(uin)
            print("  LLBot 自动登录: %s" % msg)
        else:
            print("  用法: qq status | qq start | qq stop | qq account <QQ号>")


# ======================================================================
# CLI 实现
# ======================================================================
def _api_request(cfg, method, path, payload=None, timeout=15):
    ctl = cfg.get("control") or {}
    base = "http://%s:%s" % (ctl.get("host") or "127.0.0.1", ctl.get("port") or 8790)
    headers = {"Content-Type": "application/json"}
    if ctl.get("token"):
        headers["X-API-Token"] = ctl["token"]
    data = json.dumps(payload or {}, ensure_ascii=False).encode("utf-8") if method != "GET" else None
    req = urllib.request.Request(base + path, data=data, headers=headers, method=method)
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read().decode("utf-8", "replace"))


def _banner(app):
    cfg = app.cfg
    LOG.info("=" * 60)
    LOG.info("%s v%s 启动 | PID=%s | 目录=%s", APP_NAME, VERSION, os.getpid(), BASE_DIR)
    LOG.info("监控对象: %s", ", ".join("%s(%s)" % (u["name"], u["mid"]) for u in cfg["bilibili"]["users"]))
    LOG.info("推送目标: %s", app.monitor.notifier.targets_desc())
    LOG.info("日志文件: %s", os.path.join(LOG_DIR, "app.log"))
    LOG.info("=" * 60)


def _ensure_qq_thread(app, logger=LOG):
    """后台确保 QQ 协议端在线（未运行则拉起 LLBot），不阻塞主流程。"""
    def _run():
        if not app.llbot.onebot_alive():
            logger.info("检测到 QQ 协议端未运行，正在尝试拉起 LLBot ...")
            res = app.llbot.start()
            if not res.get("started") and res.get("reason") not in ("already_running",):
                logger.warning("QQ 协议端未就绪：%s（监控仍会运行，推送可能失败）", res)
        else:
            logger.info("QQ 协议端已在线")

    threading.Thread(target=_run, name="ensure-qq", daemon=True).start()


def cmd_gui(args):
    """图形界面模式：启动监控 + 控制 API + 桌面窗口（tkinter，标准库）。"""
    setup_logging(LOG_DIR, console=not getattr(sys, "frozen", False))
    try:
        import gui
    except Exception as e:  # noqa: BLE001
        LOG.error("图形界面不可用（当前 Python 缺少 tkinter）: %r", e)
        print("当前 Python 缺少 tkinter，回退为命令行模式（run）。")
        return cmd_run(argparse.Namespace(dry=False))
    cfg = load_config()
    if not cfg:
        try:
            import tkinter as tk
            from tkinter import messagebox
            r = tk.Tk()
            r.withdraw()
            messagebox.showerror(APP_NAME, "缺少或无法解析配置文件：\n%s" % config_path())
            r.destroy()
        except Exception:  # noqa: BLE001
            pass
        return 1
    # 单实例：已有实例在跑时不再启动第二份，只把它窗口叫出来
    if not _single_instance_lock():
        LOG.info("检测到已有实例在运行，请求显示其主窗口后退出（本次不再启动）")
        if _request_show_existing(cfg):
            return 0
        try:
            import tkinter as tk
            from tkinter import messagebox
            r = tk.Tk()
            r.withdraw()
            messagebox.showinfo(APP_NAME, "已经有一个「%s」在运行了。\n请查看任务栏或右下角托盘图标（右键可退出）。" % APP_NAME)
            r.destroy()
        except Exception:  # noqa: BLE001
            pass
        return 0
    probs = validate_config(cfg)
    if probs:
        LOG.error("配置校验失败: %s", "; ".join(probs))
        return 1
    app = App(cfg, dry_run=getattr(args, "dry", False))
    try:
        start_control_server(app)
    except OSError as e:
        LOG.error("控制端口被占用（可能已有一个 %s 在运行）: %r", APP_NAME, e)
        try:
            import tkinter as tk
            from tkinter import messagebox
            r = tk.Tk()
            r.withdraw()
            messagebox.showwarning(APP_NAME, "已经有一个 %s 在运行（控制端口被占用）。\n"
                                            "如需查看请打开它的窗口；如需重启，请先退出旧实例。" % APP_NAME)
            r.destroy()
        except Exception:  # noqa: BLE001
            pass
        return 2
    _banner(app)
    _ensure_qq_thread(app)
    threading.Thread(target=app.monitor.run_forever, kwargs={"stop_event": app.stop_event},
                     name="monitor-loop", daemon=True).start()
    try:
        gui.run_gui(app)
    finally:
        app.stop_event.set()
        if app.http_server:
            try:
                app.http_server.shutdown()
            except Exception:  # noqa: BLE001
                pass
        # 本程序拉起的 QQ 协议端一并停掉，不在后台留下进程（外部已在跑的 LLBot 不受影响）
        try:
            app.llbot.stop(wait=3)
        except Exception:  # noqa: BLE001
            LOG.warning("停止 QQ 协议端时出错", exc_info=True)
        LOG.info("%s 已退出", APP_NAME)
        # 兜底：若仍有非守护线程/句柄拖住进程，1.2 秒后强制结束，保证「退出」是真的退出
        timer = threading.Timer(1.2, lambda: os._exit(0))
        timer.daemon = True
        timer.start()
    return 0


def cmd_run(args):
    setup_logging(LOG_DIR)
    try:
        if os.name == "nt":
            import ctypes
            ctypes.windll.kernel32.SetConsoleTitleW("%s 监控程序 v%s" % (APP_NAME, VERSION))
    except Exception:  # noqa: BLE001
        pass
    cfg = load_config()
    if not cfg:
        return 1
    probs = validate_config(cfg)
    if probs:
        LOG.error("配置校验失败: %s", "; ".join(probs))
        return 1
    if not _single_instance_lock():
        LOG.error("已经有一个 %s 在运行，本次启动已取消（可用 status 查看，或先 stop 再启动）", APP_NAME)
        return 2
    config_app = App(cfg, dry_run=getattr(args, "dry", False))
    try:
        start_control_server(config_app)
    except OSError as e:
        LOG.error("控制端口被占用（可能已有一个 %s 在运行）: %r", APP_NAME, e)
        return 2
    _banner(config_app)
    _ensure_qq_thread(config_app)

    interactive = False
    try:
        interactive = bool(sys.stdin and sys.stdin.isatty())
    except Exception:  # noqa: BLE001
        interactive = False
    if interactive:
        InteractiveShell(config_app).start()
    else:
        LOG.info("标准输入非交互终端，未启用命令行交互窗口（仍可用 status/logs 命令或控制 API）")

    try:
        config_app.monitor.run_forever(stop_event=config_app.stop_event)
    except KeyboardInterrupt:
        LOG.info("收到 Ctrl+C，正在退出")
    finally:
        config_app.stop_event.set()
        if config_app.http_server:
            config_app.http_server.shutdown()
        LOG.info("%s 已退出", APP_NAME)
    return 0


def cmd_once(args):
    setup_logging(LOG_DIR)
    cfg = load_config()
    if not cfg:
        return 1
    mon = Monitor(cfg, dry_run=args.dry)
    mon.run_once()
    return 0


def cmd_test_push(args):
    cfg = load_config()
    if not cfg:
        return 1
    try:
        res = _api_request(cfg, "POST", "/test-push", {"text": args.text} if args.text else {})
        print(json.dumps(res, ensure_ascii=False, indent=2))
        return 0 if res.get("ok") else 1
    except Exception:  # noqa: BLE001
        mon = Notifier(cfg.get("push") or {})
        mon.dry_run = False
        errs = mon.send_text(args.text or "【测试】B站监控推送链路已连通，收到这条说明 QQ 推送可用。")
        print("直接发送:", "失败 " + "; ".join(errs) if errs else "成功 -> " + mon.targets_desc())
        return 1 if errs else 0


def cmd_status(args):
    cfg = load_config()
    if not cfg:
        return 1
    try:
        res = _api_request(cfg, "GET", "/status")
        print(json.dumps(res, ensure_ascii=False, indent=2))
        return 0
    except Exception as e:  # noqa: BLE001
        print(json.dumps({"ok": False, "error": "程序未运行或控制 API 不可达", "detail": repr(e)},
                         ensure_ascii=False, indent=2))
        return 1


def cmd_logs(args):
    setup_logging(LOG_DIR, console=False)
    names = {"app": "app.log", "monitor": "monitor.log", "llbot": "llbot.log"}
    name = names.get(args.source)
    if not name:
        print("source 只能是 app / monitor / llbot")
        return 1
    p = os.path.join(LOG_DIR, name)
    if not os.path.isfile(p):
        print("日志文件不存在:", p)
        return 1
    with open(p, "r", encoding="utf-8", errors="replace") as f:
        for line in f.readlines()[-args.n:]:
            print(line.rstrip("\n"))
    return 0


def cmd_stop(args):
    cfg = load_config()
    if not cfg:
        return 1
    try:
        res = _api_request(cfg, "POST", "/shutdown", timeout=8)
        print(json.dumps(res, ensure_ascii=False))
        return 0 if res.get("ok") else 1
    except Exception as e:  # noqa: BLE001
        print("未发现运行中的实例（或控制 API 不可达）: %r" % e)
        return 1


def cmd_probe(args):
    cfg = load_config()
    if not cfg:
        return 1
    try:
        res = _api_request(cfg, "POST", "/probe", {"mid": args.mid} if args.mid else {}, timeout=90)
    except Exception:  # noqa: BLE001
        app = App(cfg)
        _, res = app.probe(args.mid)
        res = res.get("result", res)
    print(json.dumps(res, ensure_ascii=False, indent=2))
    return 0


def cmd_setup(args):
    setup_logging(LOG_DIR, console=False)
    wizard(None)
    return 0


def cmd_ai(args):
    setup_logging(LOG_DIR, console=False)
    cfg = load_config(required=False) or {}
    app = App(cfg) if cfg else None
    if app:
        print(json.dumps(app.manifest(), ensure_ascii=False, indent=2))
    else:
        for base in (BUNDLE_DIR, BASE_DIR):
            p = os.path.join(base, "ai", "manifest.json")
            if os.path.isfile(p):
                print(open(p, encoding="utf-8").read())
                return 0
    return 0


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    ap = argparse.ArgumentParser(prog=APP_NAME, description="B站UP主 + 毛怪 hanserLIVE 监控推送 QQ")
    ap.add_argument("--version", action="version", version="%s %s" % (APP_NAME, VERSION))
    sub = ap.add_subparsers(dest="cmd")
    p = sub.add_parser("gui", help="图形界面（默认，双击 exe 即进入）")
    p.add_argument("--dry", action="store_true")
    p.set_defaults(func=cmd_gui)
    p = sub.add_parser("run", help="命令行常驻运行")
    p.add_argument("--dry", action="store_true")
    p.set_defaults(func=cmd_run)
    p = sub.add_parser("once", help="只跑一轮")
    p.add_argument("--dry", action="store_true")
    p.set_defaults(func=cmd_once)
    p = sub.add_parser("test-push", help="发送测试消息")
    p.add_argument("--text", default=None)
    p.set_defaults(func=cmd_test_push)
    p = sub.add_parser("status", help="查看运行状态（JSON）")
    p.set_defaults(func=cmd_status)
    p = sub.add_parser("logs", help="查看日志")
    p.add_argument("-n", type=int, default=100)
    p.add_argument("--source", default="app", choices=["app", "monitor", "llbot"])
    p.set_defaults(func=cmd_logs)
    p = sub.add_parser("stop", help="停止运行中的实例")
    p.set_defaults(func=cmd_stop)
    p = sub.add_parser("probe", help="探测数据源可达性")
    p.add_argument("--mid", type=int, default=None)
    p.set_defaults(func=cmd_probe)
    p = sub.add_parser("ai", help="输出 AI 工具清单 JSON")
    p.set_defaults(func=cmd_ai)
    p = sub.add_parser("setup", help="问答式配置向导（写入 config.json）")
    p.set_defaults(func=cmd_setup)

    if not argv:
        # 双击 exe 无参数 → 优先进入图形界面；没有 tkinter 环境则回退命令行常驻
        has_tk = True
        try:
            import tkinter  # noqa: F401
        except Exception:  # noqa: BLE001
            has_tk = False
        if has_tk:
            return cmd_gui(argparse.Namespace(dry=False))
        return cmd_run(argparse.Namespace(dry=False))
    # 兼容旧参数：--once / --dry / --resend-test
    if argv[0] in ("--once", "-once"):
        return cmd_once(argparse.Namespace(dry="--dry" in argv))
    if argv[0] in ("--resend-test", "-resend-test"):
        return cmd_test_push(argparse.Namespace(text=None))
    args = ap.parse_args(argv)
    if not getattr(args, "func", None):
        ap.print_help()
        return 1
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
