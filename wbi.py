# -*- coding: utf-8 -*-
"""B站匿名访问工具：buvid cookies + WBI 签名（仅用 Python 标准库）。"""
import hashlib
import http.cookiejar
import json
import time
import urllib.error
import urllib.parse
import urllib.request

UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36")

MIXIN_TAB = [46, 47, 18, 2, 53, 8, 23, 32, 15, 50, 10, 31, 58, 3, 45, 35,
             27, 43, 5, 49, 33, 9, 42, 19, 29, 28, 14, 39, 12, 38, 41, 13,
             37, 48, 7, 16, 24, 55, 40, 61, 26, 17, 0, 1, 60, 51, 30, 4,
             22, 25, 54, 21, 56, 59, 6, 63, 57, 62, 11, 36, 20, 34, 44, 52]


class BiliClient:
    """带匿名 cookies 与 wbi 签名的轻量客户端，全部接口免登录。"""

    def __init__(self):
        self.jar = http.cookiejar.CookieJar()
        self.opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(self.jar))
        self._mixin = None
        self._mixin_ts = 0
        self._cookies_ts = 0

    def _raw_get(self, url, referer="https://www.bilibili.com/", timeout=15):
        req = urllib.request.Request(url, headers={
            "User-Agent": UA,
            "Referer": referer,
            "Accept": "application/json, text/plain, */*",
            "Accept-Language": "zh-CN,zh;q=0.9",
        })
        with self.opener.open(req, timeout=timeout) as r:
            return json.loads(r.read().decode("utf-8", "replace"))

    def _ensure_cookies(self):
        if self.jar and time.time() - self._cookies_ts < 3600:
            return
        try:
            spi = self._raw_get("https://api.bilibili.com/x/frontend/finger/spi")
            data = spi.get("data") or {}
            for name, val in (("buvid3", data.get("b_3")), ("buvid4", data.get("b_4")),
                              ("b_nut", str(int(time.time())))):
                if not val:
                    continue
                ck = http.cookiejar.Cookie(0, name, val, None, False, ".bilibili.com",
                                           False, False, "/", True, False, None,
                                           True, None, None, {})
                self.jar.set_cookie(ck)
            self._cookies_ts = time.time()
        except Exception:
            pass

    def _ensure_mixin(self):
        if self._mixin and time.time() - self._mixin_ts < 6 * 3600:
            return
        nav = self._raw_get("https://api.bilibili.com/x/web-interface/nav")
        wbi = (nav.get("data") or {}).get("wbi_img") or {}
        img = wbi["img_url"].rsplit("/", 1)[-1].split(".")[0]
        sub = wbi["sub_url"].rsplit("/", 1)[-1].split(".")[0]
        raw = img + sub
        self._mixin = "".join(raw[i] for i in MIXIN_TAB)[:32]
        self._mixin_ts = time.time()

    def signed_url(self, url, params):
        self._ensure_mixin()
        p = dict(params)
        p["wts"] = str(int(time.time()))
        clean = [(k, "".join(ch for ch in str(v) if ch not in "!'()*"))
                 for k, v in sorted(p.items())]
        q = urllib.parse.urlencode(clean)
        w = hashlib.md5((q + self._mixin).encode()).hexdigest()
        return url + "?" + q + "&w_rid=" + w

    def get_json(self, url, referer="https://www.bilibili.com/", timeout=15):
        return self._raw_get(url, referer=referer, timeout=timeout)

    def signed_get(self, url, params, referer="https://www.bilibili.com/", timeout=15):
        last = None
        for attempt in range(2):
            self._ensure_cookies()
            try:
                return self._raw_get(self.signed_url(url, params), referer=referer, timeout=timeout)
            except urllib.error.HTTPError as e:
                if e.code in (412, 403):
                    last = {"code": -e.code, "message": "HTTP %s 被风控拦截" % e.code}
                else:
                    raise
            if attempt == 0:
                time.sleep(6)
                self._cookies_ts = 0  # 强制刷新匿名 cookie 后重试
        return last


# 兼容下面的导入写法
import urllib.error  # noqa: E402
