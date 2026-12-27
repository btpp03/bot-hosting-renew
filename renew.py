#!/usr/bin/env python3
"""bot-hosting.net Free plan auto-renewal.

1) GitHub password + TOTP login (requests) -> OAuth -> bot-hosting.net session cookie
2) Read /dash/billings SSR payload -> freeRenewalOpensAt / freeRenewalDueAt
3) Before opensAt -> silent exit
4) Get a Turnstile token (self-rendered widget, SeleniumBase UC, residential proxy)
5) POST /api/billing/renew-free {turnstileToken} with the session cookie
6) Verify the new due date; Telegram on real success / failure only

Env: GH_EMAIL GH_PASSWORD GH_TOTP TG_BOT_TOKEN TG_CHAT_ID PROXY (socks5://...) FORCE=1 (test)
"""
import base64
import hashlib
import hmac
import os
import re
import struct
import sys
import time
from datetime import datetime, timedelta, timezone

import requests

UA = ("Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36")
BASE = "https://bot-hosting.net"
SITEKEY = "0x4AAAAAADQmbqPdInKayDXc"
REPO_URL = "https://github.com/btpp03/bot-hosting-renew"


def log(*a):
    print(*a, flush=True)


def bj(iso):
    d = datetime.fromisoformat(iso.replace("Z", "+00:00"))
    return (d + timedelta(hours=8)).strftime("%Y-%m-%d %H:%M") + " 北京"


def tg(text):
    tok = os.environ.get("TG_BOT_TOKEN", "").strip()
    chat = os.environ.get("TG_CHAT_ID", "").strip()
    if not tok or not chat:
        log("[tg] not configured, skip")
        return
    try:
        r = requests.post("https://api.telegram.org/bot%s/sendMessage" % tok,
                          json={"chat_id": chat, "text": text,
                                "disable_web_page_preview": True}, timeout=20)
        log("[tg]", r.status_code, r.json().get("ok"))
    except Exception as e:
        log("[tg] error:", e)


def totp(seed, digits=6, period=30):
    seed = seed.strip().replace(" ", "")
    key = base64.b32decode(seed + "=" * (-len(seed) % 8), casefold=True)
    msg = struct.pack(">Q", int(time.time()) // period)
    h = hmac.new(key, msg, hashlib.sha1).digest()
    o = h[-1] & 0x0F
    return str((struct.unpack(">I", h[o:o + 4])[0] & 0x7FFFFFFF) % 10 ** digits).zfill(digits)


def find_token(html):
    for p in (r'name="authenticity_token"[^>]*value="([^"]+)"',
              r'value="([^"]+)"[^>]*name="authenticity_token"'):
        m = re.search(p, html)
        if m:
            return m.group(1)
    return None


def gh_session():
    email = os.environ.get("GH_EMAIL", "btpp03@gmail.com")
    pw = os.environ.get("GH_PASSWORD", "")
    seed = os.environ.get("GH_TOTP", "")
    if not pw or not seed:
        raise SystemExit("GH_PASSWORD / GH_TOTP env missing")
    s = requests.Session()
    s.headers.update({"User-Agent": UA, "Accept-Language": "en-US,en;q=0.9"})
    proxy = os.environ.get("PROXY", "").strip()
    if proxy:
        # 走和 Turnstile 同一个住宅出口：GA runner 的 Azure IP 会被判 RENEW_AUTOMATED
        s.proxies.update({"http": proxy, "https": proxy})
        log("session via proxy:", proxy)

    r = s.get("https://github.com/login", timeout=25)
    tok = find_token(r.text)
    if not tok:
        raise RuntimeError("github /login: no authenticity_token")
    r = s.post("https://github.com/session", data={
        "authenticity_token": tok, "login": email, "password": pw,
        "webauthn_support": "supported", "webauthn_iuv": "",
    }, timeout=25)
    log("github pwd:", r.status_code, r.url.split("?")[0])
    if "two-factor" in r.url:
        r2 = s.get("https://github.com/sessions/two-factor/app", timeout=25)
        tok2 = find_token(r2.text)
        r3 = s.post("https://github.com/sessions/two-factor", data={
            "authenticity_token": tok2, "app_otp": totp(seed),
        }, timeout=25)
        log("github 2fa:", r3.status_code, r3.url.split("?")[0])
        if "two-factor" in r3.url:
            raise RuntimeError("GitHub 2FA rejected")
    elif "/login" in r.url:
        raise RuntimeError("GitHub password rejected")

    r = s.get(BASE + "/login/github?redirect=%2Fdash%2Fbillings", timeout=30)
    log("bot-hosting oauth:", r.status_code, r.url.split("?")[0])
    names = [c.name for c in s.cookies if "bot-hosting" in c.domain]
    if "session_token" not in names:
        raise RuntimeError("no session_token after oauth: %s" % names)
    return s


def billing(s):
    r = s.get(BASE + "/dash/billings", timeout=30)
    html = r.text
    m_open = re.search(r'freeRenewalOpensAt:"([^"]+)"', html)
    m_due = re.search(r'freeRenewalDueAt:"([^"]+)"', html)
    m_tier = re.search(r'accountTier:"([^"]+)"', html)
    return {"opens": m_open.group(1) if m_open else None,
            "due": m_due.group(1) if m_due else None,
            "tier": m_tier.group(1) if m_tier else None,
            "len": len(html)}


def renew_attempt(s, proxy):
    """One Turnstile token + one POST. Returns (kind, detail)."""
    from ts_token import get_token
    token = get_token(BASE + "/", SITEKEY, proxy=proxy, timeout=60, attempts=3)
    if not token:
        return "token_fail", "Turnstile 没拿到票"
    log("turnstile token:", len(token), "chars")
    r = s.post(BASE + "/api/billing/renew-free",
               json={"turnstileToken": token}, timeout=30,
               headers={"Origin": BASE, "Referer": BASE + "/dash/billings",
                        "Sec-Fetch-Site": "same-origin", "Sec-Fetch-Mode": "cors",
                        "Sec-Fetch-Dest": "empty"})
    log("renew POST:", r.status_code, (r.text or "")[:300])
    try:
        j = r.json()
    except Exception:
        j = {}
    if r.status_code == 200:
        return "ok", j
    code = j.get("code") or ""
    err = j.get("error") or (r.text or "")[:200]
    if code == "RENEW_TOO_EARLY":
        return "too_early", err
    if r.status_code == 403:
        return "bot_check", err
    if code == "RENEW_AUTOMATED":
        return "automated", err
    return "error", "%s %s" % (r.status_code, err)


def main():
    force = os.environ.get("FORCE") == "1"
    s = gh_session()
    b = billing(s)
    log("tier:", b["tier"], "| opens:", b["opens"], "| due:", b["due"])
    if not b["due"]:
        log("no freeRenewalDueAt (not a free plan?) -> exit")
        return 0
    now = datetime.now(timezone.utc)
    t_open = datetime.fromisoformat(b["opens"].replace("Z", "+00:00")) if b["opens"] else now
    if now < t_open and not force:
        log("not in window yet (opens %s) -> silent" % bj(b["opens"]))
        return 0

    proxy = os.environ.get("PROXY", "").strip() or None
    extra = [x.strip() for x in os.environ.get("PROXY_LIST", "").split(",") if x.strip()]
    cands = ([proxy] + [x for x in extra if x != proxy]) if proxy else (extra or [None])
    kinds = []
    for cand in cands:
        if cand:
            s.proxies.update({"http": cand, "https": cand})
        for i in range(3):
            kind, detail = renew_attempt(s, cand)
            kinds.append(kind)
            if kind in ("ok", "too_early", "automated"):
                break
            time.sleep(2)
        if kinds and kinds[-1] in ("ok", "too_early", "automated"):
            break
        log("exit %s failed (%s) -> next exit" % (cand, kinds[-1]))

    if "ok" in kinds:
        b2 = billing(s)
        log("after renew -> opens:", b2["opens"], "| due:", b2["due"])
        if b2["due"] and b2["due"] != b["due"]:
            tg("✅ bot-hosting 续期成功\n到期 %s → %s" % (bj(b["due"]), bj(b2["due"])))
        else:
            tg("⚠️ bot-hosting renew 返回成功但到期时间没变（due=%s）" % b2["due"])
        return 0
    if "too_early" in kinds:
        log("RENEW_TOO_EARLY (already renewed recently) -> silent exit")
        return 0

    reason = {"bot_check": "Turnstile 票被服务端拒（Bot check failed）",
              "token_fail": "Turnstile 没拿到票",
              "automated": "被服务端判定自动化（RENEW_AUTOMATED）",
              "error": "续期请求失败"}.get(kinds[-1], kinds[-1])
    tg("❌ bot-hosting 续期失败：%s\n%s" % (reason, REPO_URL))
    return 1


if __name__ == "__main__":
    sys.exit(main())
