# -*- coding: utf-8 -*-
"""OneBot 11（LLBot / NapCat 等）HTTP 推送：给指定好友、指定群发消息（支持附带图片）。"""
import base64
import io
import json
import logging
import time
import urllib.request

try:  # 可选依赖：本地压缩并保持原图比例（打包 exe 时已内置 Pillow）
    from PIL import Image
except Exception:  # noqa: BLE001
    Image = None

LOG = logging.getLogger("notify")

_UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
       "(KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36")
THUMB_SUFFIX = "@480w.jpg"            # B站服务端缩略图：只按宽度缩放，保持原比例、不裁剪
CROP_SUFFIX = "@320w_320h_1c.jpg"     # 兜底：个别 png 源只有这种裁成方形的变体可用
MAX_WIDTH = 640                       # 本地压缩后的最大宽度（保持长宽比）
MAX_BYTES = 4_000_000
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


def _shrink_image(raw, max_width=MAX_WIDTH):
    """本地按宽度等比缩小并转 JPEG；保持原始长宽比，绝不裁剪。没有 Pillow 时原样返回。"""
    if Image is None:
        return raw
    try:
        im = Image.open(io.BytesIO(raw))
        im.load()
        w, h = im.size
        if w <= 0 or h <= 0:
            return raw
        if w > max_width:
            nh = max(1, int(round(h * max_width / float(w))))
            im = im.resize((max_width, nh), Image.LANCZOS)
        if im.mode in ("RGBA", "LA", "P"):
            im = im.convert("RGBA")
            bg = Image.new("RGB", im.size, (255, 255, 255))
            bg.paste(im, mask=im.split()[-1])
            im = bg
        elif im.mode != "RGB":
            im = im.convert("RGB")
        buf = io.BytesIO()
        im.save(buf, "JPEG", quality=85, optimize=True)
        out = buf.getvalue()
        return out if out else raw
    except Exception as e:  # noqa: BLE001
        LOG.debug("本地压缩失败，使用原图: %r", e)
        return raw


def fetch_image_b64(url, referer="https://www.bilibili.com/", timeout=12):
    """下载图片并转 base64。

    候选顺序（https 优先、http 兜底）：
      1) 服务端等比缩略图 @480w.jpg（不裁剪）
      2) 原图
      3) 方形裁切 @320w_320h_1c.jpg（仅作最后兜底）
    下载后再用 Pillow 按宽度等比压缩成 JPEG，保证长宽比与画面完整。
    B站新上传的图偶尔首次 403，最多重试 2 轮。
    """
    if not url:
        return None
    if url.startswith("//"):
        url = "https:" + url
    alt = "https://" + url[len("http://"):] if url.startswith("http://") else url
    cands = []
    for u in (alt, url):
        base = u.split("?", 1)[0]
        if "hdslb.com" in base and "@" not in base.rsplit("/", 1)[-1]:
            for c in (base + THUMB_SUFFIX, base, base + CROP_SUFFIX):
                if c not in cands:
                    cands.append(c)
        elif u not in cands:
            cands.append(u)
    last_err = None
    for attempt in range(2):
        for c in cands:
            try:
                raw = _download(c, referer, timeout, max_bytes=MAX_BYTES)
            except Exception as e:  # noqa: BLE001
                last_err = e
                raw = None
            if raw:
                raw = _shrink_image(raw)
                return base64.b64encode(raw).decode("ascii")
        if attempt == 0:
            time.sleep(1.0)
    LOG.warning("图片下载失败 %s: %r", url, last_err)
    return None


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
