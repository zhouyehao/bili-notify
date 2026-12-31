# -*- coding: utf-8 -*-
"""OneBot 11（LLBot / NapCat 等）HTTP 推送：给指定好友、指定群发消息。"""
import json
import urllib.request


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

    def send_text(self, text):
        """发往所有配置的好友与群；返回错误列表（空 = 全部成功）。"""
        if self.dry_run or not self.base:
            print("[dry-run push] %s" % text.replace("\n", " | "))
            return []
        errs = []
        for uid in self.private:
            try:
                r = _post(self.base + "/send_private_msg", {"user_id": uid, "message": text}, self.token)
                if r.get("status") != "ok" and r.get("retcode") not in (0, None):
                    errs.append("好友 %s: %s" % (uid, r))
            except Exception as e:  # noqa: BLE001
                errs.append("好友 %s: %r" % (uid, e))
        for gid in self.groups:
            try:
                r = _post(self.base + "/send_group_msg", {"group_id": gid, "message": text}, self.token)
                if r.get("status") != "ok" and r.get("retcode") not in (0, None):
                    errs.append("群 %s: %s" % (gid, r))
            except Exception as e:  # noqa: BLE001
                errs.append("群 %s: %r" % (gid, e))
        if not self.private and not self.groups:
            errs.append("未配置任何推送目标")
        return errs
