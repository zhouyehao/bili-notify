# -*- coding: utf-8 -*-
"""OneBot 11（LLBot / NapCat 等）HTTP 推送：给指定好友、指定群发消息（支持附带图片）。"""
import base64
import json
import logging
import urllib.request

LOG = logging.getLogger("notify")

_UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
       "(KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36")
THUMB_SUFFIX = "@320w_320h_1c.jpg"   # B站图片缩略图后缀（原图几百 KB → 十几 KB）
MAX_IMAGES = 6


def thumb_url(url, suffix=THUMB_SUFFIX):
    """把 B 站图片地址变成小尺寸缩略图；非 B 站图原样返回。"""
    if not url:
        return ""
    if url.startswith("//"):
        url = "https:" + url
    if "hdslb.com" not in url:
        return url
    base = url.split("?", 1)[0]
    if "@" in base.rsplit("/", 1)[-1]:
        return base
    return base + suffix


def _download(url, referer, timeout, max_bytes=1500000):
    req = urllib.request.Request(url, headers={
        "User-Agent": _UA, "Referer": referer,
        "Accept": "image/avif,image/webp,image/*,*/*;q=0.8"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        raw = r.read(max_bytes + 1)
    if not raw or len(raw) > max_bytes:
        return None
    return raw


def fetch_image_b64(url, referer="https://www.bilibili.com/", timeout=12):
    """下载图片并转 base64（先试缩略图，失败退回原图；再失败返回 None）。"""
    if not url:
        return None
    if url.startswith("//"):
        url = "https:" + url
    raw = None
    try:
        raw = _download(thumb_url(url), referer, timeout)
    except Exception:  # noqa: BLE001
        raw = None
    if raw is None:
        try:
            raw = _download(url, referer, timeout)
        except Exception as e:  # noqa: BLE001
            LOG.warning("图片下载失败 %s: %r", url, e)
            return None
    return base64.b64encode(raw).decode("ascii") if raw else None


def build_message(text, images_b64=None):
    """纯文本 → 字符串；带图 → OneBot 11 消息段数组（text + image）。"""
    if not images_b64:
        return text
    segs = [{"type": "text", "data": {"text": text}}]
    for b64 in images_b64:
        segs.append({"type": "image", "data": {"file": "base64://" + b64}})
    return segs


def _post(url, payload, token="", timeout=10):
    data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    headers = {"Content-Type": "application/json"}
    if token:
        headers["Authorization"] = "Bearer %s" % token
    req = urllib.request.Request(url, data=data, headers=headers, method="POST")
    with urllib.request.urlopen(req, timeout=timeout) as r:
        body = r.read().decode("utf-8", "replace")
    try:
        return json.loads(body)
    except ValueError:
        return {"raw": body}


def onebot_call(base, token, action, payload=None, timeout=8):
    """调用 OneBot HTTP Action，返回 (ok, data_or_error)。"""
    base = (base or "").rstrip("/")
    if not base:
        return False, "未配置 OneBot HTTP 地址"
    try:
        r = _post("%s/%s" % (base, action), payload or {}, token, timeout=timeout)
    except Exception as e:  # noqa: BLE001
        return False, repr(e)
    if isinstance(r, dict) and (r.get("status") == "ok" or r.get("retcode") in (0, None)):
        return True, r.get("data")
    return False, r


class Notifier:
    def __init__(self, push_cfg, dry_run=False):
        self.base = (push_cfg.get("onebot_http") or "").rstrip("/")
        self.token = push_cfg.get("access_token") or ""
        self.private = [int(x) for x in push_cfg.get("private_targets") or []]
        self.groups = [int(x) for x in push_cfg.get("group_targets") or []]
        self.dry_run = dry_run

    def targets_desc(self):
        p = ["好友:%s" % x for x in self.private]
        g = ["群:%s" % x for x in self.groups]
        return ", ".join(p + g) or "（未配置推送目标）"

    def login_info(self):
        return onebot_call(self.base, self.token, "get_login_info")

    def _prepare_images(self, images):
        """把图片地址列表变成 base64 列表（下载失败的直接跳过）。"""
        out = []
        for u in (images or [])[:MAX_IMAGES]:
            b64 = fetch_image_b64(u)
            if b64:
                out.append(b64)
        return out

    def _send_one(self, action, id_key, target, text, images_b64):
        payload = {id_key: target, "message": build_message(text, images_b64)}
        err = None
        try:
            r = _post(self.base + "/" + action, payload, self.token, timeout=25)
            if r.get("status") == "ok" or r.get("retcode") in (0, None):
                return None
            err = str(r)
        except Exception as e:  # noqa: BLE001
            err = repr(e)
        if images_b64:
            # 带图发送失败 → 退回纯文本再试一次，保证文字必达
            try:
                r2 = _post(self.base + "/" + action, {id_key: target, "message": text},
                           self.token, timeout=15)
                if r2.get("status") == "ok" or r2.get("retcode") in (0, None):
                    LOG.warning("带图消息发送失败，已降级为纯文本: %s", err)
                    return None
            except Exception:  # noqa: BLE001
                pass
        return err

    def send_text(self, text, images=None):
        """发往所有配置的好友与群，可附带图片；返回错误列表（空 = 全部成功）。"""
        imgs_b64 = []
        if images:
            imgs_b64 = self._prepare_images(images)
        if self.dry_run or not self.base:
            print("[dry-run push] %s%s" % (text.replace("\n", " | "),
                                           (" | [图片x%d]" % len(imgs_b64)) if imgs_b64 else ""))
            return []
        errs = []
        for uid in self.private:
            err = self._send_one("send_private_msg", "user_id", uid, text, imgs_b64)
            if err:
                errs.append("好友 %s: %s" % (uid, err))
        for gid in self.groups:
            err = self._send_one("send_group_msg", "group_id", gid, text, imgs_b64)
            if err:
                errs.append("群 %s: %s" % (gid, err))
        if not self.private and not self.groups:
            errs.append("未配置任何推送目标")
        return errs
