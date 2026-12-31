# -*- coding: utf-8 -*-
"""四个数据源的采集函数，全部返回普通 dict/list，失败不抛异常，只带 error 字段。"""
import json
import time
import urllib.parse
import urllib.request

from wbi import BiliClient, UA

_bili = BiliClient()
_MAOGUAI_UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
               "(KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36")


def _maoguai_get(url, timeout=15):
    req = urllib.request.Request(url, headers={"User-Agent": _MAOGUAI_UA,
                                               "Accept": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read().decode("utf-8", "replace"))


# ---------- B站 直播状态 ----------
def fetch_live(mid, room_id=None):
    """返回 {"live": 0/1, "title":..., "roomid":..., "url":..., "online":.., "area":.., "cover":..}
    或 {"error":...}。

    优先用直播间信息接口 room/v1/Room/get_info（带人气/分区/封面），
    失败时退回更稳的 room/v1/Room/getRoomInfoOld（只含 liveStatus/title）。
    """
    if room_id:
        try:
            d = _bili.get_json(
                "https://api.live.bilibili.com/room/v1/Room/get_info?room_id=%s" % room_id,
                referer="https://live.bilibili.com/%s" % room_id)
            if d.get("code") == 0 and isinstance(d.get("data"), dict):
                data = d["data"]
                rid = data.get("room_id") or room_id
                raw = int(data.get("live_status") or 0)
                return {
                    "live": 1 if raw == 1 else 0,
                    "round": raw == 2,
                    "title": data.get("title") or "",
                    "roomid": rid,
                    "url": "https://live.bilibili.com/%s" % rid,
                    "online": int(data.get("online") or 0),
                    "area": " · ".join(x for x in (data.get("parent_area_name"),
                                                   data.get("area_name")) if x),
                    "cover": data.get("user_cover") or data.get("cover") or "",
                    "attention": int(data.get("attention") or 0),
                }
        except Exception:  # noqa: BLE001
            pass
    try:
        d = _bili.get_json(
            "https://api.live.bilibili.com/room/v1/Room/getRoomInfoOld?mid=%s" % mid,
            referer="https://space.bilibili.com/%s" % mid)
        if d.get("code") != 0:
            return {"error": "code=%s %s" % (d.get("code"), d.get("message"))}
        data = d.get("data") or {}
        raw = int(data.get("liveStatus") or 0)
        return {
            "live": 1 if raw == 1 else 0,
            "round": raw == 2,
            "title": data.get("title") or "",
            "roomid": data.get("roomid"),
            "url": data.get("url") or ("https://live.bilibili.com/%s" % data.get("roomid")),
            "online": int(data.get("online") or 0),
            "area": "",
            "cover": data.get("cover") or "",
        }
    except Exception as e:  # noqa: BLE001
        return {"error": repr(e)}


# ---------- B站 新投稿 ----------
def fetch_videos(mid, ps=8):
    """返回 [{"bvid","title","pubdate"}]，新→旧；失败返回 {"error":...}"""
    last_err = "unknown"
    for attempt in range(2):
        try:
            d = _bili.get_json(
                "https://api.bilibili.com/x/series/recArchivesByKeywords?"
                "mid=%s&keywords=&ps=%s&pn=1" % (mid, ps),
                referer="https://space.bilibili.com/%s/video" % mid)
            if d.get("code") != 0:
                last_err = "code=%s %s" % (d.get("code"), d.get("message"))
            else:
                arr = (d.get("data") or {}).get("archives") or []
                return [{
                    "bvid": a.get("bvid"),
                    "title": a.get("title") or "",
                    "pubdate": int(a.get("pubdate") or 0),
                } for a in arr]
        except Exception as e:  # noqa: BLE001
            last_err = repr(e)
        if attempt == 0:
            time.sleep(8)
    return {"error": last_err}


# ---------- B站 新动态 ----------
def fetch_dynamics(mid, limit=6):
    """返回 [{"id","ts","text","url"}]，新→旧；失败返回 {"error":...}。风控偶发空列表，重试一次。"""
    last_err = "unknown"
    for attempt in range(2):
        res = _fetch_dynamics_once(mid, limit)
        if isinstance(res, list):
            return res
        last_err = res.get("error") or "unknown"
        if attempt == 0:
            time.sleep(8)
    return {"error": last_err}


def _fetch_dynamics_once(mid, limit=6):
    try:
        d = _bili.signed_get(
            "https://api.bilibili.com/x/polymer/web-dynamic/v1/feed/space",
            {"host_mid": mid, "features": "itemOpusStyle"},
            referer="https://space.bilibili.com/%s/dynamic" % mid)
        if d.get("code") != 0:
            return {"error": "code=%s %s" % (d.get("code"), d.get("message"))}
        items = (d.get("data") or {}).get("items") or []
        if not items:
            return {"error": "动态列表为空（可能被风控静默，稍后重试）"}
        out = []
        for it in items[:limit]:
            author = (it.get("modules") or {}).get("module_author") or {}
            dyn = (it.get("modules") or {}).get("module_dynamic") or {}
            desc = dyn.get("desc") or {}
            text = (desc.get("text") or "").strip()
            major = dyn.get("major") or {}
            url = "https://t.bilibili.com/%s" % it.get("id_str")
            if major.get("archive"):
                a = major["archive"]
                text = "[视频] " + (a.get("title") or text)
                url = "https://www.bilibili.com/video/%s" % a.get("bvid")
            elif major.get("opus"):
                o = major["opus"]
                summary = ((o.get("summary") or {}).get("text") or "").strip()
                if summary:
                    text = summary
                pics = len(o.get("pics") or [])
                if pics and "[图片]" not in text:
                    text = (text + " [图片x%d]" % pics).strip()
            elif major.get("draw"):
                items_ = major["draw"].get("items") or []
                if not text:
                    text = "[图片x%d]" % len(items_)
            out.append({
                "id": str(it.get("id_str") or ""),
                "ts": int(author.get("pub_ts") or 0),
                "text": text,
                "url": url,
            })
        return out
    except Exception as e:  # noqa: BLE001
        return {"error": repr(e)}


# ---------- 毛怪俱乐部 hanserLIVE 帖子 ----------
def fetch_maoguai(uid=1, size=10):
    """返回 [{"id","title","content","post_time","url"}]，新→旧；失败返回 {"error":...}"""
    try:
        d = _maoguai_get("https://2550505.com/post/user/list?"
                         + urllib.parse.urlencode({"uid": uid, "pageNum": 1, "pageSize": size}))
        if d.get("code") not in (0, None):
            return {"error": "code=%s" % d.get("code")}
        lst = d.get("list") or []
        out = []
        for x in lst:
            out.append({
                "id": int(x.get("id") or 0),
                "title": (x.get("title") or "").strip(),
                "content": (x.get("content") or "").strip(),
                "post_time": x.get("post_time") or "",
                "url": "https://2550505.com/postDetails/%s" % x.get("id"),
            })
        return out
    except Exception as e:  # noqa: BLE001
        return {"error": repr(e)}


__all__ = ["fetch_live", "fetch_videos", "fetch_dynamics", "fetch_maoguai", "UA"]
