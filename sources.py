# -*- coding: utf-8 -*-
"""四个数据源的采集函数，全部返回普通 dict/list，失败不抛异常，只带 error 字段。"""
import json
import re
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
def _parse_arc_list(arr):
    out = []
    for a in arr or []:
        bvid = a.get("bvid")
        if not bvid:
            continue
        out.append({
            "bvid": bvid,
            "title": a.get("title") or "",
            "pubdate": int(a.get("pubdate") or a.get("ctime") or 0),
            "cover": a.get("pic") or "",
        })
    return out


_VIDEOS_BLOCK_UNTIL = [0.0]  # 投稿接口 412 后的冷却截止时间（避免连续触发风控）


def fetch_videos(mid, ps=8):
    """返回 [{"bvid","title","pubdate"}]，新→旧；失败返回 {"error":...}

    主接口 x/series/recArchivesByKeywords 偶尔 412（风控），改为：
    主接口一次 -> 失败则用 WBI 签名的 x/space/wbi/arc/search 兜底；
    若两个都被 412，则进入冷却期，冷却期内直接返回 error 不再发请求。
    """
    now = time.time()
    if now < _VIDEOS_BLOCK_UNTIL[0]:
        return {"error": "投稿接口冷却中（风控 412），%d 秒后重试" %
                int(_VIDEOS_BLOCK_UNTIL[0] - now)}
    last_err = "unknown"
    ref = "https://space.bilibili.com/%s/video" % mid
    try:
        d = _bili.get_json(
            "https://api.bilibili.com/x/series/recArchivesByKeywords?"
            "mid=%s&keywords=&ps=%s&pn=1" % (mid, ps), referer=ref)
        if d.get("code") == 0:
            return _parse_arc_list((d.get("data") or {}).get("archives"))
        last_err = "code=%s %s" % (d.get("code"), d.get("message"))
    except Exception as e:  # noqa: BLE001
        last_err = repr(e)
    if not any(k in last_err for k in ("412", "风控", "-352")):
        # 非风控错误，稍等再试一次主接口
        time.sleep(4)
        try:
            d = _bili.get_json(
                "https://api.bilibili.com/x/series/recArchivesByKeywords?"
                "mid=%s&keywords=&ps=%s&pn=1" % (mid, ps), referer=ref)
            if d.get("code") == 0:
                return _parse_arc_list((d.get("data") or {}).get("archives"))
            last_err = "code=%s %s" % (d.get("code"), d.get("message"))
        except Exception as e:  # noqa: BLE001
            last_err = repr(e)
    # WBI 签名兜底：空间投稿列表
    try:
        d = _bili.signed_get(
            "https://api.bilibili.com/x/space/wbi/arc/search",
            {"mid": mid, "ps": ps, "pn": 1, "order": "pubdate", "tid": 0},
            referer=ref)
        if isinstance(d, dict) and d.get("code") == 0:
            arr = ((d.get("data") or {}).get("list") or {}).get("vlist") or []
            res = _parse_arc_list(arr)
            _VIDEOS_BLOCK_UNTIL[0] = 0.0
            return res
        if isinstance(d, dict):
            last_err = "code=%s %s" % (d.get("code"), d.get("message"))
    except Exception as e:  # noqa: BLE001
        last_err = repr(e)
    if "412" in last_err or "风控" in last_err or "-352" in last_err:
        _VIDEOS_BLOCK_UNTIL[0] = time.time() + 900
        return {"error": "投稿接口触发风控（%s），冷却 15 分钟后自动重试" % last_err,
                "risk": True}
    return {"error": last_err}


# ---------- B站 新动态 ----------
def fetch_dynamics(mid, limit=6):
    """返回 [{"id","ts","text","url"}]，新→旧；失败返回 {"error":...}。

    两个接口都试并合并去重：
      - polymer feed/space：带时间戳、含视频投稿动态，但经常被风控静默（code=0 但 items=[]）
      - opus feed/space：图文动态专用，目前很稳定，但没有时间戳、不含视频动态
    """
    last_err = "动态列表为空（可能被风控静默，稍后重试）"
    for attempt in range(2):
        got = {}
        res_a = _fetch_dynamics_polymer(mid, 12)
        poly_ok = False
        if isinstance(res_a, dict):
            last_err = res_a.get("error") or last_err
        else:
            poly_ok = bool(res_a)
            for x in res_a:
                if x.get("id"):
                    got[x["id"]] = x
        res_b = _fetch_dynamics_opus(mid, 20)
        if isinstance(res_b, dict):
            if not got:
                last_err = res_b.get("error") or last_err
        else:
            for x in res_b:
                old = got.get(x["id"])
                if old is None:
                    got[x["id"]] = x
                else:
                    if not old.get("text") and x.get("text"):
                        old["text"] = x["text"]
                    if not old.get("pics") and x.get("pics"):
                        old["pics"] = x["pics"]
                    if not old.get("title") and x.get("title"):
                        old["title"] = x["title"]
        if got:
            items = sorted(got.values(), key=lambda x: _id_num(x.get("id")), reverse=True)
            if not poly_ok:
                # polymer 被风控静默时，opus 列表只有标题，逐条查详情补全正文
                for x in items[:6]:
                    det = _fetch_opus_detail(x["id"])
                    if isinstance(det, dict) and det.get("text"):
                        if len(det["text"]) > len(x.get("text") or ""):
                            x["text"] = det["text"]
                        if det.get("title"):
                            x["title"] = det["title"]
                    time.sleep(0.15)
            return items[:limit]
        if attempt == 0:
            time.sleep(6)
    return {"error": last_err}


def _id_num(v):
    try:
        return int(str(v or "").strip() or 0)
    except ValueError:
        return 0


def _fetch_dynamics_polymer(mid, limit=12):
    try:
        d = _bili.signed_get(
            "https://api.bilibili.com/x/polymer/web-dynamic/v1/feed/space",
            {"host_mid": mid, "offset": "", "timezone_offset": -480, "features": "itemOpusStyle"},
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
            pics = []
            bvid = ""
            dtitle = ""
            if major.get("archive"):
                a = major["archive"]
                bvid = a.get("bvid") or ""
                text = "[视频] " + (a.get("title") or text)
                url = "https://www.bilibili.com/video/%s" % a.get("bvid")
                if a.get("cover"):
                    pics.append(a["cover"])
            elif major.get("opus"):
                o = major["opus"]
                summary = ((o.get("summary") or {}).get("text") or "").strip()
                otitle = (o.get("title") or "").strip()
                dtitle = otitle
                if otitle and summary and otitle not in summary:
                    text = otitle + "\n" + summary
                elif otitle:
                    text = otitle
                elif summary:
                    text = summary
                for pp in (o.get("pics") or []):
                    pu = pp.get("url") if isinstance(pp, dict) else None
                    if pu:
                        pics.append(pu)
            elif major.get("draw"):
                for pp in (major["draw"].get("items") or []):
                    pu = pp.get("src") if isinstance(pp, dict) else None
                    if pu:
                        pics.append(pu)
            out.append({
                "id": str(it.get("id_str") or ""),
                "ts": int(author.get("pub_ts") or 0),
                "text": text,
                "url": url,
                "pics": pics,
                "bvid": bvid,
                "title": dtitle,
            })
        return out
    except Exception as e:  # noqa: BLE001
        return {"error": repr(e)}


def _fetch_dynamics_opus(mid, limit=20):
    """图文动态列表（opus feed），稳定但无时间戳、不含视频投稿动态；
    且 content 只有标题不带正文 —— 正文需靠 polymer 或详情接口补齐。"""
    try:
        d = _bili.get_json(
            "https://api.bilibili.com/x/polymer/web-dynamic/v1/opus/feed/space"
            "?host_mid=%s&page=1&type=all" % mid,
            referer="https://space.bilibili.com/%s/dynamic" % mid)
        if d.get("code") != 0:
            return {"error": "code=%s %s" % (d.get("code"), d.get("message"))}
        items = (d.get("data") or {}).get("items") or []
        if not items:
            return {"error": "动态列表为空（可能被风控静默，稍后重试）"}
        out = []
        for it in items[:limit]:
            oid = str(it.get("opus_id") or it.get("id") or "").strip()
            if not oid:
                continue
            cov = it.get("cover") if isinstance(it.get("cover"), dict) else {}
            pic = cov.get("url") if cov else ""
            out.append({
                "id": oid,
                "ts": 0,
                "text": (it.get("content") or "").strip(),
                "url": "https://www.bilibili.com/opus/%s" % oid,
                "pics": [pic] if pic else [],
                "title": "",
            })
        return out
    except Exception as e:  # noqa: BLE001
        return {"error": repr(e)}


def _fetch_opus_detail(oid):
    """图文动态详情：返回完整正文（标题 + 段落文字），失败返回 None。"""
    try:
        d = _bili.get_json(
            "https://api.bilibili.com/x/polymer/web-dynamic/v1/opus/detail"
            "?timezone_offset=-480&id=%s" % oid,
            referer="https://www.bilibili.com/opus/%s" % oid)
        if d.get("code") != 0:
            return None
        mods = ((d.get("data") or {}).get("item") or {}).get("modules") or []
        title, parts = "", []
        for m in mods:
            if not isinstance(m, dict):
                continue
            t = m.get("module_type")
            if t == "MODULE_TYPE_TITLE":
                title = ((m.get("module_title") or {}).get("text") or "").strip()
            elif t == "MODULE_TYPE_CONTENT":
                paras = ((m.get("module_content") or {}).get("paragraphs") or [])
                for p in paras:
                    nodes = ((p.get("text") or {}).get("nodes") or []) if isinstance(p, dict) else []
                    words = []
                    for n in nodes:
                        w = ((n.get("word") or {}).get("words") if isinstance(n, dict) else None)
                        if w:
                            words.append(w)
                    line = "".join(words).strip()
                    if line:
                        parts.append(line)
        text = title
        body = "\n".join(parts)
        if body and title and title not in body:
            text = title + "\n" + body
        elif body:
            text = body
        if not text:
            return None
        return {"title": title, "text": text}
    except Exception:  # noqa: BLE001
        return None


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


# ---------- B站 用户搜索 / 资料（添加监控对象时用） ----------
_SPACE_RE = re.compile(r"space\.bilibili\.com/(\d+)")
_LIVE_RE = re.compile(r"live\.bilibili\.com/(?:h5/)?(\d+)")
_INT_RE = re.compile(r"-?\d+")


def _as_int(v):
    if isinstance(v, bool):
        return int(v)
    if isinstance(v, (int, float)):
        return int(v)
    m = _INT_RE.search(str(v or ""))
    return int(m.group(0)) if m else 0


def resolve_user_input(text):
    """把输入解析成 UID：纯数字 UID / space.bilibili.com/<uid> / live.bilibili.com/<room>。
    返回 (mid or None, note)。mid 为 None 且 note 为空 → 不是 UID/链接，按昵称关键词搜索。
    """
    t = (text or "").strip()
    if not t:
        return None, "请先输入内容"
    m = _SPACE_RE.search(t)
    if m:
        return int(m.group(1)), ""
    m = _LIVE_RE.search(t)
    if m:
        rid = int(m.group(1))
        try:
            d = _bili.get_json("https://api.live.bilibili.com/room/v1/Room/get_info?room_id=%s" % rid,
                               referer="https://live.bilibili.com/%s" % rid)
            uid = (d.get("data") or {}).get("uid") if d.get("code") == 0 else None
            if uid:
                return int(uid), "直播间 %s 对应 UID %s" % (rid, uid)
            return None, "没能从直播间 %s 解析出 UP 主" % rid
        except Exception as e:  # noqa: BLE001
            return None, "解析直播间链接失败：%r" % e
    if t.isdigit():
        return int(t), ""
    return None, ""


def search_users(keyword, limit=10):
    """按昵称搜索 UP 主。返回 [{"mid","name","fans","sign","verify"}]，或 {"error":...}。"""
    kw = (keyword or "").strip()
    if not kw:
        return []
    last_err = "unknown"
    for attempt in range(2):
        try:
            params = {"search_type": "bili_user", "keyword": kw, "page": 1, "page_size": limit}
            url = _bili.signed_url("https://api.bilibili.com/x/web-interface/wbi/search/type", params)
            d = _bili.get_json(url, referer="https://search.bilibili.com/upuser?keyword=%s"
                                % urllib.parse.quote(kw))
            if d.get("code") != 0:
                last_err = "code=%s %s" % (d.get("code"), d.get("message"))
            else:
                out = []
                for r in (((d.get("data") or {}).get("result")) or [])[:limit]:
                    name = re.sub(r"<[^>]+>", "", r.get("uname") or "").strip()
                    ov = r.get("official_verify")
                    verify = ""
                    if isinstance(ov, dict) and int(ov.get("type") or -1) in (0, 1):
                        verify = (ov.get("desc") or "").strip()
                    out.append({
                        "mid": _as_int(r.get("mid")),
                        "name": name,
                        "fans": _as_int(r.get("fans")),
                        "sign": (r.get("usign") or "").strip(),
                        "verify": verify,
                    })
                return out
        except Exception as e:  # noqa: BLE001
            last_err = repr(e)
        if attempt == 0:
            time.sleep(3)
    return {"error": last_err}


def fetch_user_info(mid):
    """查 UID 的昵称 / 粉丝 / 直播间。返回 {"mid","name","fans","sign","room_id","live","title"} 或 {"error":...}"""
    mid = int(mid)
    name = ""
    fans = 0
    sign = ""
    err = None
    try:
        d = _bili.get_json("https://api.bilibili.com/x/web-interface/card?mid=%s&photo=false" % mid,
                           referer="https://space.bilibili.com/%s" % mid)
        if d.get("code") == 0:
            data = d.get("data") or {}
            card = data.get("card") or {}
            name = (card.get("name") or "").strip()
            fans = _as_int(card.get("fans"))
            sign = (card.get("sign") or "").strip()
        else:
            err = "code=%s %s" % (d.get("code"), d.get("message"))
    except Exception as e:  # noqa: BLE001
        err = repr(e)
    room_id = None
    live = 0
    title = ""
    try:
        r = _bili.get_json("https://api.live.bilibili.com/room/v1/Room/getRoomInfoOld?mid=%s" % mid,
                           referer="https://space.bilibili.com/%s" % mid)
        if r.get("code") == 0:
            rd = r.get("data") or {}
            rid = rd.get("roomid")
            room_id = int(rid) if rid else None
            raw = int(rd.get("liveStatus") or 0)
            live = 1 if raw == 1 else 0
            title = rd.get("title") or ""
    except Exception:  # noqa: BLE001
        pass
    if not name:
        return {"error": err or "未找到 UID %s 对应的 UP 主" % mid}
    return {"mid": mid, "name": name, "fans": fans, "sign": sign,
            "room_id": room_id, "live": live, "title": title}


__all__ = ["fetch_live", "fetch_videos", "fetch_dynamics", "fetch_maoguai",
           "search_users", "fetch_user_info", "resolve_user_input", "UA"]
