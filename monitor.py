# -*- coding: utf-8 -*-
"""监控核心：轮询 B 站 3 位 UP（开播/下播/投稿/动态）+ 毛怪俱乐部 hanserLIVE 帖子，去重后推送 QQ。

可独立运行，也被 app.py 作为模块调用（app.py 负责常驻、日志、控制 API 与 QQ 协议端拉起）。
"""
import json
import logging
import os
import random
import threading
import time

from notify import Notifier
from paths import BASE_DIR, STATE_FILE
from sources import fetch_dynamics, fetch_live, fetch_maoguai, fetch_videos

LOG = logging.getLogger("monitor")


def load_json(path, default):
    try:
        with open(path, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception:  # noqa: BLE001
        return default


def save_json(path, data):
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=1)
    os.replace(tmp, path)


def fmt_duration(sec):
    sec = max(0, int(sec))
    h, m = sec // 3600, (sec % 3600) // 60
    if h:
        return "%d 小时 %d 分钟" % (h, m)
    return "%d 分钟" % m


def clip(text, n):
    """截断过长文本；保留原有换行（每行内折叠多余空白，去掉多余空行）。"""
    lines = [" ".join(ln.split()) for ln in (text or "").splitlines()]
    text = "\n".join(lines).strip()
    while "\n\n\n" in text:
        text = text.replace("\n\n\n", "\n\n")
    return text if len(text) <= n else text[:n].rstrip() + "…"


class Monitor:
    def __init__(self, cfg, dry_run=False, state_file=STATE_FILE):
        self.cfg = cfg
        self.dry_run = bool(dry_run)
        self.state_file = state_file
        self.state = load_json(self.state_file, {})
        if not isinstance(self.state, dict):
            self.state = {}
        self.notifier = Notifier(cfg.get("push") or {}, dry_run=self.dry_run)
        self.first_run = not self.state.get("initialized")
        self._lock = threading.RLock()
        self._cache_lock = threading.Lock()
        self._live_cache = {}
        self._stats_cache = {}
        self._updated_at = int(self.state.get("updated_at") or 0)
        self._wake_live = threading.Event()
        self._wake_content = threading.Event()
        self.started_at = int(time.time())
        self.stats = {
            "last_live_poll": 0,
            "last_content_poll": 0,
            "last_push_ts": 0,
            "push_ok": 0,
            "push_fail": 0,
            "live_polls": 0,
            "content_polls": 0,
            "source_errors": {},  # 来源 -> 最近一次错误
        }
        self.running = False
        self.pause = False
        # 运行中热添的 UP：第一轮只静默建基线（不补推开播/历史内容）
        self._baseline_mids = set()
        self._users_mids = {str(u.get("mid")) for u in ((cfg.get("bilibili") or {}).get("users") or [])}

    # ---------------- 推送 ----------------
    # QQ 协议端刚启动/掉线重登时连接会被拒，推送不能只试一次就丢掉
    _PUSH_RETRY_DELAYS = (5, 10, 15, 20, 30, 30, 45, 60, 60, 60, 60, 90, 90, 120, 120, 150, 150, 180)

    @staticmethod
    def _is_transient_push_error(errs):
        s = " ".join(errs or [])
        keys = ("URLError", "Connection", "Timeout", "timed out", "refused", "reset",
                "10061", "10053", "10054", "10060", "Remote end", "暂时不可用")
        return any(k in s for k in keys)

    def _retry_push(self, text, kind, images):
        """连接类失败（QQ 协议端未就绪/登录失效）时后台重试，成功后计入 push_ok。"""
        for delay in self._PUSH_RETRY_DELAYS:
            time.sleep(delay)
            errs = self.notifier.send_text(text, images=images)
            self.stats["last_push_ts"] = int(time.time())
            if not errs:
                self.stats["push_ok"] += 1
                LOG.info("已重试推送成功[%s]: %s", kind, text.replace("\n", " | "))
                self._cache_stats()
                return
            self.stats["push_fail"] += 1
            LOG.warning("推送重试仍失败[%s]: %s", kind, "; ".join(errs))
            self._cache_stats()
        LOG.error("推送多次重试仍失败，放弃[%s]: %s", kind, text.replace("\n", " | "))

    def emit(self, text, kind, images=None):
        errs = self.notifier.send_text(text, images=images)
        self.stats["last_push_ts"] = int(time.time())
        if errs:
            self.stats["push_fail"] += 1
            LOG.error("推送失败[%s]: %s（若为连接失败将自动重试）", kind, "; ".join(errs))
            if self._is_transient_push_error(errs):
                threading.Thread(target=self._retry_push, args=(text, kind, images),
                                 name="push-retry", daemon=True).start()
        else:
            self.stats["push_ok"] += 1
            LOG.info("已推送[%s]: %s", kind, text.replace("\n", " | "))
        self._cache_stats()

    def _source_ok(self, key):
        self.stats["source_errors"].pop(key, None)

    def _source_err(self, key, msg):
        self.stats["source_errors"][key] = {"ts": int(time.time()), "error": msg}

    def _cache_live(self, mid, name, st):
        with self._cache_lock:
            self._live_cache[str(mid)] = {
                "name": name, "live": bool((st or {}).get("live")),
                "title": (st or {}).get("title") or "", "since": (st or {}).get("since") or 0,
                "online": (st or {}).get("online") or 0, "area": (st or {}).get("area") or "",
                "url": (st or {}).get("url") or "", "cover": (st or {}).get("cover") or "",
                "room_id": (st or {}).get("room_id") or "",
                "round": bool((st or {}).get("round")),
            }

    def _cache_stats(self):
        with self._cache_lock:
            self._stats_cache = json.loads(json.dumps(self.stats, ensure_ascii=False))
            self._updated_at = int(self.state.get("updated_at") or self._updated_at or 0)

    # ---------------- 直播状态 ----------------
    def check_live(self, only_live=False):
        with self._lock:
            self._check_live_locked(only_live=only_live)

    def _check_live_locked(self, only_live=False, quiet=False):
        """直播检测。

        - only_live=False：检测全部 UP（开播检测，所有人）
        - only_live=True ：只复查当前处于开播中的人（下播检测，频率更高）
        """
        live_state = self.state.setdefault("live", {})
        for u in self.cfg["bilibili"]["users"]:
            mid, name = str(u["mid"]), u["name"]
            prev = live_state.get(mid) or {"live": 0, "since": 0, "title": ""}
            if only_live and int(prev.get("live") or 0) != 1:
                continue
            info = fetch_live(mid, room_id=u.get("room_id"))
            if "error" in info:
                self._source_err("live:%s" % name, info["error"])
                LOG.warning("直播状态获取失败 %s(%s): %s", name, mid, info["error"])
                continue
            self._source_ok("live:%s" % name)
            now_live = info["live"]
            title = info["title"]
            room_url = info.get("url") or "https://live.bilibili.com/%s" % info.get("roomid")
            if self.first_run or mid in self._baseline_mids:
                live_state[mid] = {"live": now_live, "since": int(time.time()) if now_live else 0,
                                   "title": title, "online": info.get("online") or 0,
                                   "area": info.get("area") or "", "url": room_url,
                                   "cover": info.get("cover") or "", "room_id": info.get("roomid") or "",
                                   "round": bool(info.get("round"))}
                self._baseline_mids.discard(mid)
                if not quiet:
                    LOG.info("基线[直播] %s: live=%s title=%s", name, now_live, title)
            elif now_live == 1 and int(prev.get("live") or 0) == 0:
                now = int(time.time())
                live_state[mid] = {"live": 1, "since": now, "title": title,
                                   "online": info.get("online") or 0, "area": info.get("area") or "",
                                   "url": room_url, "cover": info.get("cover") or "",
                                   "room_id": info.get("roomid") or "", "round": False}
                extra = []
                if info.get("area"):
                    extra.append("分区：%s" % info["area"])
                cover = info.get("cover") or ""
                self.emit("【开播】%s 开播了\n标题：%s\n%s"
                          % (name, title or "（无标题）", "\n".join(extra)),
                          "live_on", images=[cover] if cover else None)
            elif now_live == 0 and int(prev.get("live") or 0) == 1:
                since = int(prev.get("since") or 0)
                dur = ("直播时长约 %s\n" % fmt_duration(time.time() - since)) if since else ""
                live_state[mid] = {"live": 0, "since": 0, "title": title, "online": 0,
                                   "area": info.get("area") or "", "url": room_url,
                                   "cover": info.get("cover") or "", "room_id": info.get("roomid") or "",
                                   "round": bool(info.get("round"))}
                self.emit("【下播】%s 下播了\n%s" % (name, dur.rstrip("\n")), "live_off")
            else:
                live_state[mid] = {"live": now_live, "since": (prev.get("since", 0) if now_live else 0), "title": title,
                                   "online": info.get("online") or 0, "area": info.get("area") or "",
                                   "url": room_url, "cover": info.get("cover") or "",
                                   "room_id": info.get("roomid") or "",
                                   "round": bool(info.get("round"))}
            self._cache_live(mid, name, live_state[mid])
            time.sleep(0.5 if not quiet else 0.3)
        if not quiet:
            self.stats["last_live_poll"] = int(time.time())
            self.stats["live_polls"] += 1
        self._cache_stats()

    def any_live(self):
        try:
            return any(int(v.get("live") or 0) == 1 for v in (self.state.get("live") or {}).values())
        except Exception:  # noqa: BLE001
            return False

    # ---------------- 投稿 / 动态 / 帖子 ----------------
    def check_content(self):
        with self._lock:
            self._check_content_locked()

    def _check_content_locked(self):
        bcfg = self.cfg.get("bilibili") or {}
        mcfg = self.cfg.get("maoguai") or {}
        users = list(bcfg.get("users") or [])
        vids_map = self.state.get("videos") or {}
        seen_map = self.state.get("dyn_seen") or {}
        wv, wd = bcfg.get("watch_videos", True), bcfg.get("watch_dynamics", True)

        def _no_baseline(u):
            mid = str(u["mid"])
            return (wv and mid not in vids_map) or (wd and mid not in seen_map)

        # 刚加的账号（还没建基线）优先查，避免等待期间发的内容被基线吞掉
        users.sort(key=lambda u: 0 if _no_baseline(u) else 1)
        # 投稿接口风控严：每 3 轮内容检测才查一次投稿（视频动态仍由动态接口实时覆盖）
        self._content_round = getattr(self, "_content_round", 0) + 1
        do_video = self._content_round % 3 == 1
        for u in users:
            mid, name = str(u["mid"]), u["name"]
            if wv and (do_video or mid not in vids_map):
                self._check_videos(mid, name)
            if wd:
                self._check_dynamics(mid, name)
                time.sleep(0.5)
        if mcfg.get("enabled", True):
            self._check_maoguai()
        save_json(self.state_file, self.state)
        self.stats["last_content_poll"] = int(time.time())
        self.stats["content_polls"] += 1
        self._cache_stats()

    def _check_videos(self, mid, name):
        vids = self.state.setdefault("videos", {})
        res = fetch_videos(mid)
        if isinstance(res, dict) and "error" in res:
            if res.get("risk") or "冷却" in res["error"]:
                # 风控冷却属于已知限流，不算数据源故障，也不在界面报错
                LOG.info("投稿接口冷却中 %s(%s): %s", name, mid, res["error"])
            else:
                self._source_err("video:%s" % name, res["error"])
                LOG.warning("投稿获取失败 %s(%s): %s", name, mid, res["error"])
            return
        if not res:
            return
        self._source_ok("video:%s" % name)
        newest = max(x["pubdate"] for x in res)
        last = vids.get(mid)
        if self.first_run or last is None:
            vids[mid] = newest
            LOG.info("基线[投稿] %s: 最新 %s", name, clip(next(x["title"] for x in res if x["pubdate"] == newest), 40))
            return
        fresh = sorted([x for x in res if x["pubdate"] > last], key=lambda x: x["pubdate"])
        for x in fresh:
            cover = x.get("cover") or ""
            self.emit("【新投稿】%s\n标题：%s" % (name, x["title"]),
                      "video", images=[cover] if cover else None)
            time.sleep(0.6)
        if fresh:
            vids[mid] = max(x["pubdate"] for x in fresh)

    def _check_dynamics(self, mid, name):
        seen_map = self.state.setdefault("dyn_seen", {})
        res = fetch_dynamics(mid)
        if isinstance(res, dict) and "error" in res:
            self._source_err("dynamic:%s" % name, res["error"])
            LOG.warning("动态获取失败 %s(%s): %s", name, mid, res["error"])
            return
        if not res:
            return
        self._source_ok("dynamic:%s" % name)
        seen = seen_map.get(mid) or []
        if self.first_run or not seen:
            seen_map[mid] = [x["id"] for x in res][:40]
            LOG.info("基线[动态] %s: 最新 %s", name, clip(res[0]["text"], 40))
            return
        fresh = [x for x in res if x["id"] not in seen and x["id"]]
        for x in sorted(fresh, key=lambda x: (int(x.get("ts") or 0), int(x.get("id") or 0))):
            pics = [u for u in (x.get("pics") or []) if u]
            text = "【新动态】%s" % name
            body = clip(x.get("text") or "", 120)
            title = (x.get("title") or "").strip()
            if title:
                rest = body[len(title):].lstrip("\n") if body.startswith(title) else body
                text += "\n【%s】" % title
                if rest:
                    text += "\n" + rest
            elif body:
                text += "\n" + body
            self.emit(text, "dynamic", images=pics[:6])
            # 视频投稿动态已推过，记下 bvid 时间，避免投稿接口稍后再推一遍
            if x.get("bvid") and int(x.get("ts") or 0) > 0:
                vids = self.state.setdefault("videos", {})
                if mid in vids and int(x["ts"]) > int(vids.get(mid) or 0):
                    vids[mid] = int(x["ts"])
            time.sleep(0.6)
        if fresh:
            seen_map[mid] = ([x["id"] for x in res] + seen)[:40]

    def _check_maoguai(self):
        m = self.cfg["maoguai"]
        res = fetch_maoguai(m.get("uid", 1), size=10)
        if isinstance(res, dict) and "error" in res:
            self._source_err("maoguai", res["error"])
            LOG.warning("毛怪帖子获取失败: %s", res["error"])
            return
        if not res:
            return
        self._source_ok("maoguai")
        seen = self.state.get("maoguai_seen") or []
        if self.first_run or not seen:
            self.state["maoguai_seen"] = [x["id"] for x in res][:40]
            LOG.info("基线[毛怪] %s: 最新 %s", m.get("name", "hanserLIVE"), clip(res[0]["title"], 40))
            return
        fresh = [x for x in res if x["id"] not in seen]
        for x in sorted(fresh, key=lambda x: x["id"]):
            body = clip(x["content"], 100) if x["content"] and x["content"] != "RT" else ""
            text = "【毛怪帖子】%s\n标题：%s" % (m.get("name", "hanserLIVE"), x["title"] or "（无标题）")
            if body:
                text += "\n内容：%s" % body
            self.emit(text, "maoguai")
            time.sleep(0.6)
        if fresh:
            self.state["maoguai_seen"] = ([x["id"] for x in res] + seen)[:40]

    # ---------------- 轮询控制 ----------------
    def poll_now(self, include_content=True):
        """立即执行一轮检查（同步返回摘要）。"""
        with self._lock:
            self._check_live_locked()
            if include_content:
                self._check_content_locked()
            self.state["initialized"] = True
            self.state["updated_at"] = int(time.time())
            save_json(self.state_file, self.state)
            self.first_run = False
            self._cache_stats()
            return self.summary()

    def run_once(self, include_content=True):
        return self.poll_now(include_content=include_content)

    def run_forever(self, stop_event=None):
        stop_event = stop_event or threading.Event()
        cfg = self.cfg
        LOG.info("监控启动：%d 位 UP，推送目标 %s", len(cfg["bilibili"]["users"]),
                 self.notifier.targets_desc())
        self.running = True
        last_live = last_live_active = last_content = 0.0
        try:
            while not stop_event.is_set():
                if self.pause:
                    stop_event.wait(0.5)
                    continue
                now = time.time()
                try:
                    with self._lock:
                        # 1) 开播检测：低频扫所有人
                        if now - last_live >= self.cfg.get("interval_live", 40) or self._wake_live.is_set():
                            self._wake_live.clear()
                            self._check_live_locked()
                            last_live = time.time() + random.uniform(0, 6)
                            last_live_active = time.time()
                        # 2) 下播检测：只对开播中的人高频复查
                        elif self.any_live() and now - last_live_active >= self.cfg.get(
                                "interval_live_active", 20) and not self.first_run:
                            self._check_live_locked(only_live=True, quiet=True)
                            last_live_active = time.time() + random.uniform(0, 4)
                        # 3) 内容检测
                        if now - last_content >= self.cfg.get("interval_content", 60) or self._wake_content.is_set():
                            self._wake_content.clear()
                            self._check_content_locked()
                            last_content = time.time() + random.uniform(0, 4)
                        if self.first_run:
                            self.state["initialized"] = True
                            self.state["updated_at"] = int(time.time())
                            save_json(self.state_file, self.state)
                            self.first_run = False
                        self._cache_stats()
                except Exception as e:  # noqa: BLE001
                    LOG.exception("轮询异常: %r", e)
                stop_event.wait(1.0)
        finally:
            self.running = False
            LOG.info("监控循环已停止")

    def request_poll(self, content=False):
        """异步触发下一轮立即检查。"""
        self._wake_live.set()
        if content:
            self._wake_content.set()

    # ---------------- 配置 / 状态 ----------------
    def apply_config(self, new_cfg):
        # 故意不加 self._lock：轮询持锁期间也要能热更新配置（属性赋值本身是原子的）
        self.cfg = new_cfg
        self.notifier = Notifier(new_cfg.get("push") or {}, dry_run=self.dry_run)
        new_mids = {str(u.get("mid")) for u in ((new_cfg.get("bilibili") or {}).get("users") or [])}
        added = new_mids - self._users_mids
        removed = self._users_mids - new_mids
        self._users_mids = new_mids
        if added:
            # 新加的 UP 首轮静默建基线（正在直播也不推“开播”，历史投稿/动态不补推）
            self._baseline_mids |= added
            LOG.info("新增监控 UP：%s（立即静默建基线：直播/投稿/动态）", ", ".join(sorted(added)))
            self.request_poll(content=True)
        if removed:
            self._baseline_mids -= removed
            LOG.info("移除监控 UP：%s", ", ".join(sorted(removed)))
            for mid in removed:
                with self._cache_lock:
                    self._live_cache.pop(mid, None)
            got = self._lock.acquire(timeout=0.2)
            try:
                for mid in removed:
                    for k in ("live", "videos"):
                        (self.state.get(k) or {}).pop(mid, None)
                    (self.state.get("dyn_seen") or {}).pop(mid, None)
            finally:
                if got:
                    self._lock.release()
            if got:
                try:
                    save_json(self.state_file, self.state)
                except Exception:  # noqa: BLE001
                    pass
        self._cache_stats()
        LOG.info("配置热更新：监控 %d 位 UP，推送目标 %s", len(new_mids), self.notifier.targets_desc())

    def reset_baseline(self):
        with self._lock:
            self.state = {}
            self.first_run = True
            self._baseline_mids.clear()
            save_json(self.state_file, self.state)
            LOG.info("已清空去重状态，下轮将重新建立基线（不推送历史内容）")
            return self.summary()

    def snapshot_state(self):
        if self._lock.acquire(timeout=0.3):
            try:
                return json.loads(json.dumps(self.state, ensure_ascii=False))
            finally:
                self._lock.release()
        return load_json(self.state_file, {})

    def summary(self):
        """非阻塞摘要：读取缓存，不等待正在进行的轮询。"""
        with self._cache_lock:
            live_cache = json.loads(json.dumps(self._live_cache, ensure_ascii=False))
            stats = json.loads(json.dumps(self._stats_cache, ensure_ascii=False)) if self._stats_cache else {}
            updated_at = self._updated_at
        users = (self.cfg.get("bilibili") or {}).get("users") or []
        live_now = {}
        for u in users:
            mid = str(u["mid"])
            c = live_cache.get(mid) or {}
            live_now[u["name"]] = {
                "mid": u["mid"], "room_id": u.get("room_id"),
                "live": bool(c.get("live")), "title": c.get("title") or "",
                "since": c.get("since") or 0,
                "online": c.get("online") or 0, "area": c.get("area") or "",
                "url": c.get("url") or ("https://live.bilibili.com/%s" % (u.get("room_id") or "")),
                "cover": c.get("cover") or "",
                "round": bool(c.get("round")),
            }
        try:
            targets = self.notifier.targets_desc()
        except Exception:  # noqa: BLE001
            targets = ""
        return {
            "running": bool(self.running),
            "first_run": bool(self.first_run),
            "dry_run": bool(self.dry_run),
            "targets": targets,
            "live_now": live_now,
            "stats": stats,
            "updated_at": updated_at,
        }
