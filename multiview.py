# -*- coding: utf-8 -*-
"""「cos监控老大爷」多路直播同屏：房间状态、B 站取流（FLV）与本地流代理。

页面在 web/multiview.html，由控制 API（默认 8790）提供：
  GET /multiview               多画面页面
  GET /multiview/static/<file> 前端静态文件（mpegts.min.js 等）
  GET /multiview/rooms         被监控 UP 的直播状态
  GET /multiview/stream?room_id=xxx   取 FLV 播放地址（经本地代理）
  GET /multiview/proxy?u=...&rid=...  代理拉流（带 Referer，解决跨域与防盗链）
"""
import gzip
import json
import logging
import os
import urllib.parse
import urllib.request

from paths import BASE_DIR, BUNDLE_DIR
import sources

LOG = logging.getLogger("multiview")

UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36")

_ALLOWED_HOST_SUFFIXES = (".bilivideo.com", ".hdslb.com", ".bilibili.com",
                          "bilivideo.com", "hdslb.com", "bilibili.com")
_STATIC_TYPES = {
    ".js": "application/javascript; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".html": "text/html; charset=utf-8",
    ".ico": "image/x-icon",
    ".png": "image/png",
    ".svg": "image/svg+xml",
}


def web_dir():
    for d in (os.path.join(BASE_DIR, "web"), os.path.join(BUNDLE_DIR, "web")):
        if os.path.isdir(d):
            return d
    return os.path.join(BASE_DIR, "web")


def read_web_file(rel):
    """安全读取 web 目录下的静态文件；非法路径返回 None。"""
    rel = (rel or "").replace("\\", "/").lstrip("/")
    if not rel or ".." in rel.split("/"):
        return None
    root = os.path.abspath(web_dir())
    path = os.path.abspath(os.path.join(root, *rel.split("/")))
    if not path.startswith(root + os.sep) and path != root:
        return None
    if not os.path.isfile(path):
        # 允许以 .gz 形式存放静态库（体积更小，仓库/打包更省空间），读取时自动解压
        gz = path + ".gz"
        if not os.path.isfile(gz):
            return None
        with gzip.open(gz, "rb") as f:
            return f.read()
    with open(path, "rb") as f:
        return f.read()


def content_type_for(name):
    ext = os.path.splitext(name or "")[1].lower()
    return _STATIC_TYPES.get(ext, "application/octet-stream")


# --------------------------------------------------------------- 房间状态
def rooms(app, token=""):
    """返回所有被监控 UP 的直播状态（供多画面页自动上屏/添加画面使用）。
    封面地址改走本地代理，避免浏览器直连 B 站图床被防盗链拒绝（否则显示黑屏）。"""
    try:
        st = app.status()
    except Exception:  # noqa: BLE001
        st = {}
    live_now = st.get("live_now") or {}
    users = (app.cfg.get("bilibili") or {}).get("users") or []
    out = []
    for u in users:
        name = u.get("name") or str(u.get("mid"))
        info = live_now.get(name) or {}
        rid = int(u.get("room_id") or 0)
        cover = info.get("cover") or ""
        if cover:
            cover = "/multiview/proxy?u=%s&rid=%s" % (urllib.parse.quote(cover, safe=""), rid)
            if token:
                cover += "&token=%s" % urllib.parse.quote(token, safe="")
        out.append({
            "mid": str(u.get("mid") or ""),
            "name": name,
            "room_id": rid,
            "live": bool(info.get("live")),
            "round": bool(info.get("round")),
            "title": info.get("title") or "",
            "cover": cover,
            "online": info.get("online") or 0,
            "area": info.get("area") or "",
        })
    return out


# --------------------------------------------------------------- 取流
def _join_stream_url(host, base, extra):
    host, base, extra = host or "", base or "", extra or ""
    if base and not host:
        host = ""
    if not extra:
        return host + base
    if base.endswith("?") or base.endswith("&"):
        return host + base + (extra[1:] if extra.startswith("?") else extra)
    return host + base + (extra if extra.startswith("?") else "?" + extra)


def _pick_stream(data, prefer=("http_stream", "flv")):
    """在 getRoomPlayInfo 返回里挑一路可用流：优先 FLV/AVC，其次 HLS。"""
    playurl = (((data or {}).get("playurl_info") or {}).get("playurl") or {})
    streams = playurl.get("stream") or []
    cands = []
    for st in streams:
        proto = st.get("protocol_name") or ""
        for fmt in st.get("format") or []:
            fname = fmt.get("format_name") or ""
            for codec in fmt.get("codec") or []:
                if codec.get("codec_name") != "avc":
                    continue
                ui = (codec.get("url_info") or [{}])[0]
                if not ui.get("host"):
                    continue
                full = _join_stream_url(ui.get("host"), codec.get("base_url"), ui.get("extra"))
                qn = int(codec.get("current_qn") or 0)
                score = 0
                if proto == "http_stream" and fname == "flv":
                    score = 3
                elif proto == "http_hls" and fname in ("ts", "fmp4"):
                    score = 2
                elif proto == "http_hls":
                    score = 1
                cands.append((score, qn, "flv" if score == 3 else "hls", full))
    if not cands:
        return None
    cands.sort(key=lambda x: (x[0], x[1]), reverse=True)
    _, qn, typ, full = cands[0]
    return {"type": typ, "qn": qn, "url": full}


def stream_info(room_id, token=""):
    """查询房间取流地址。返回 {ok, live, type, qn, url(本地代理), message}。"""
    room_id = int(room_id or 0)
    if room_id <= 0:
        return {"ok": False, "live": False, "message": "无效的房间号"}
    referer = "https://live.bilibili.com/%s" % room_id
    api = ("https://api.live.bilibili.com/xlive/web-room/v2/index/getRoomPlayInfo"
           "?room_id=%s&protocol=0,1&format=0,1,2&codec=0,1&qn=10000&platform=web"
           "&ptype=8&dolby=5&panorama=1" % room_id)
    try:
        d = sources._bili.get_json(api, referer=referer)
    except Exception as e:  # noqa: BLE001
        return {"ok": False, "live": False, "message": "取流接口请求失败: %r" % (e,)}
    if not isinstance(d, dict) or d.get("code") != 0:
        return {"ok": False, "live": False,
                "message": "取流接口返回异常: %s" % ((d or {}).get("message") if isinstance(d, dict) else d)}
    data = d.get("data") or {}
    live_status = data.get("live_status")
    if live_status != 1:
        return {"ok": False, "live": False, "round": live_status == 2,
                "message": "轮播中（非直播）" if live_status == 2 else "未开播"}
    pick = _pick_stream(data)
    if not pick:
        return {"ok": False, "live": True, "message": "未找到可用直播流"}
    proxy_url = "/multiview/proxy?u=%s&rid=%s" % (urllib.parse.quote(pick["url"], safe=""), room_id)
    if token:
        proxy_url += "&token=%s" % urllib.parse.quote(token, safe="")
    return {"ok": True, "live": True, "type": pick["type"], "qn": pick["qn"],
            "url": proxy_url, "message": ""}


# --------------------------------------------------------------- 流代理
def _host_allowed(url):
    try:
        p = urllib.parse.urlparse(url)
    except Exception:  # noqa: BLE001
        return False
    if p.scheme not in ("http", "https"):
        return False
    host = (p.hostname or "").lower()
    return any(host == s.lstrip(".") or host.endswith(s) for s in _ALLOWED_HOST_SUFFIXES)


def proxy_stream(handler, url, room_id=""):
    """在 ControlHandler 里把上游直播流原样透传给浏览器（自动带 Referer/UA）。"""
    url = (url or "").strip()
    if not _host_allowed(url):
        return handler._send(400, {"ok": False, "error": "不支持的代理地址"})
    rid = str(room_id or "").strip()
    referer = "https://live.bilibili.com/%s" % rid if rid else "https://live.bilibili.com/"
    headers = {
        "User-Agent": UA,
        "Referer": referer,
        "Accept": "*/*",
        "Accept-Language": "zh-CN,zh;q=0.9",
    }
    req = urllib.request.Request(url, headers=headers)
    try:
        up = urllib.request.urlopen(req, timeout=15)
    except Exception as e:  # noqa: BLE001
        LOG.warning("流代理上游失败 %s: %r", url[:90], e)
        return handler._send(502, {"ok": False, "error": "上游拉流失败: %r" % (e,)})
    try:
        ctype = up.headers.get("Content-Type") or "application/octet-stream"
        length = up.headers.get("Content-Length")
        handler.send_response(200)
        handler.send_header("Content-Type", ctype)
        if length:
            handler.send_header("Content-Length", length)
        handler.send_header("Cache-Control", "no-store")
        handler.send_header("Connection", "close")
        handler.end_headers()
        handler.close_connection = True
        try:
            while True:
                chunk = up.read(65536)
                if not chunk:
                    break
                handler.wfile.write(chunk)
                handler.wfile.flush()
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
            pass  # 浏览器主动断开（切台/关画面）属正常
    finally:
        try:
            up.close()
        except Exception:  # noqa: BLE001
            pass
    return None
