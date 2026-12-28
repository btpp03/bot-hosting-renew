#!/usr/bin/env python3
"""ts_token.py — 取 Cloudflare Turnstile token（自渲染 widget + UC 过挑战）。

为什么不是 curl：token 必须由真浏览器跑出来。
为什么自渲染：很多站的 widget 要到表单最后一步才挂载，或者干脆是隐藏的；
用站点公钥自己 render 一个，就能在任何同源页面随时取票。

用法:
  xvfb-run -a python3 ts_token.py \
      --url https://www.mcserverhost.com/create-free-server \
      --sitekey 0x4AAAAAACI6D6GUyQfCx1yK \
      [--proxy socks5://127.0.0.1:10807] [--out /tmp/tok.txt] [--attempts 3]

输出: token 本身（--out 时写入文件）。失败退出码 1。

铁律:
  - token 一次性：一次 POST 就废，失败要重新 render/重跑，别复用。
  - token 约 5 分钟过期。
  - --url 必须在该 sitekey 授权域名下（同源才能过 hostname 校验）。
  - 机房 IP 挑战更硬；住宅出口（--proxy）明显更稳。
"""
import argparse
import json
import sys
import time

import os as _os
CHROME = None
for _c in (_os.environ.get("TS_CHROME"),
           "/usr/bin/google-chrome", "/usr/bin/google-chrome-stable",
           "/root/.hermes/installs/76f6e7e5145b5f39/environments/dc70c70e5a134af8a530a4dbb189fb8b/venv/lib/python3.14/site-packages/seleniumbase/drivers/chrome-linux-arm64/chrome",
           "/usr/bin/chromium", "/usr/bin/chromium-browser"):
    if _c and _os.path.exists(_c):
        CHROME = _c
        break

RENDER_JS = """
var sk = arguments[0];
var done = arguments[arguments.length-1];
window.__ts_token = '';
function render(){
  var d = document.getElementById('hermes-ts');
  if(!d){
    d = document.createElement('div');
    d.id = 'hermes-ts';
    d.style.cssText = 'position:fixed;left:30px;bottom:90px;z-index:2147483647;background:#fff;padding:10px;';
    document.body.appendChild(d);
  }
  window.turnstile.render(d, {
    sitekey: sk,
    theme: 'light',
    callback: function(t){ window.__ts_token = t; },
    'error-callback': function(){ window.__ts_token = ''; }
  });
  done('rendered');
}
if (window.turnstile && window.turnstile.render) { render(); }
else {
  var s = document.createElement('script');
  s.src = 'https://challenges.cloudflare.com/turnstile/v0/api.js?render=explicit';
  s.onload = function(){ setTimeout(render, 800); };
  s.onerror = function(){ done('script_error'); };
  document.head.appendChild(s);
}
"""

# 自渲染的 widget 没有 name 属性，先读回调，再兜底读站方自己的隐藏域
TOKEN_JS = """
var t = window.__ts_token || '';
if (!t) {
  var e = document.querySelector('[name="cf-turnstile-response"]');
  t = e ? (e.value || '') : '';
}
return t;
"""

RESET_JS = """
var d = document.getElementById('hermes-ts');
if (window.turnstile && d) { try { window.turnstile.reset(d); } catch(e) {} }
window.__ts_token = '';
return 1;
"""


def _pierce_click(d, attempts=3):
    """CDP DOM(pierce=True) 找 closed shadow root 里的 Turnstile iframe → 真鼠标点击。

    JS 的 querySelectorAll 进不去 closed shadow root（Turnstile 就是 closed），所以每次
    尝试都重新 getDocument(pierce=True) 拿当前 nodeId（nodeId 会随重渲染失效），
    再 DOM.getBoxModel 取坐标，直接 Input.dispatchMouseEvent。
    """
    def find_hits(root):
        hits = []

        def walk(n, depth=0):
            if depth > 40:
                return
            if n.get("nodeName") == "IFRAME":
                attrs = n.get("attributes") or []
                amap = {attrs[i]: attrs[i + 1] for i in range(0, len(attrs) - 1, 2)}
                src = (amap.get("src") or "").lower()
                if "challenges.cloudflare.com" in src or "turnstile" in src:
                    hits.append(n.get("nodeId"))
            for c in n.get("children") or []:
                walk(c, depth + 1)
            for sr in n.get("shadowRoots") or []:
                walk(sr, depth + 1)
            cd = n.get("contentDocument")
            if cd:
                walk(cd, depth + 1)

        walk(root)
        return hits

    for _ in range(attempts):
        try:
            d.execute_cdp_cmd("DOM.enable", {})
            root = d.execute_cdp_cmd("DOM.getDocument", {"depth": -1, "pierce": True})["root"]
            hits = find_hits(root)
            if not hits:
                print("  [warn] CDP 树里找不到 Turnstile iframe，稍后再试", file=sys.stderr)
                time.sleep(2)
                continue
            clicked = False
            for nid in hits:
                try:
                    bm = d.execute_cdp_cmd("DOM.getBoxModel", {"nodeId": nid})
                    q = bm["model"]["content"]
                    w = q[2] - q[0]
                    h = (q[5] + q[7]) / 2 - (q[1] + q[3]) / 2
                    if w < 5 or abs(h) < 5:
                        continue
                    x = int(q[0] + 30)
                    y = int((q[1] + q[5]) / 2)
                    print(f"  [info] CDP 点击 ({x},{y})", file=sys.stderr)
                    for ev in ("mouseMoved", "mousePressed", "mouseReleased"):
                        params = {"type": ev, "x": x, "y": y}
                        if ev != "mouseMoved":
                            params.update({"button": "left", "clickCount": 1})
                        d.execute_cdp_cmd("Input.dispatchMouseEvent", params)
                        time.sleep(0.2)
                    clicked = True
                except Exception as exc:
                    print(f"  [warn] click failed: {exc}", file=sys.stderr)
            if clicked:
                for _ in range(15):
                    tok = d.execute_script(TOKEN_JS) or ""
                    if tok:
                        return tok
                    time.sleep(1)
        except Exception as exc:
            print(f"  [warn] pierce failed: {exc}", file=sys.stderr)
        time.sleep(2)
    return ""


def _one_attempt(d, sitekey, timeout, debug):
    d.set_script_timeout(45)
    print(f"[info] render = {d.execute_async_script(RENDER_JS, sitekey)}", file=sys.stderr)
    time.sleep(4)

    token = d.execute_script(TOKEN_JS) or ""
    if token:
        return token

    try:
        d.uc_gui_click_captcha()          # UC 自带手势点击
    except Exception as exc:
        if debug:
            print(f"[warn] uc_gui_click_captcha: {exc}", file=sys.stderr)
    deadline = time.time() + timeout
    while time.time() < deadline:
        token = d.execute_script(TOKEN_JS) or ""
        if token:
            return token
        time.sleep(1)

    return _pierce_click(d)               # CDP 穿透 shadow DOM 点击


def _chrome_major():
    """本地 chromium 主版本号；拿不到就退回 '155'。

    必须与本地内核一致，否则 SeleniumBase 会重新下载 x86_64 的 uc_driver 覆盖掉
    arm64 版本（ARM 机器上表现为 OSError: [Errno 8] Exec format error）。
    """
    try:
        import subprocess

        out = subprocess.check_output([CHROME, "--version"]).decode("utf-8", "replace")
        return out.strip().split()[-1].split(".")[0]
    except Exception:
        return "155"


def get_token(url, sitekey, proxy=None, timeout=90, attempts=3, debug=False):
    """打开 url → 自渲染 widget → 过挑战 → 返回 token（多次重试，失败返回 ""）。"""
    from seleniumbase import Driver  # 延迟导入：只有真跑才需要

    kwargs = dict(
        uc=True,
        headless=False,       # Turnstile 看真渲染，headless 判分差
        browser="chrome",
        no_sandbox=True,
        disable_gpu=True,
    )
    if CHROME:
        kwargs["binary_location"] = CHROME
        kwargs["driver_version"] = _chrome_major()
    if proxy:
        kwargs["proxy"] = proxy

    d = Driver(**kwargs)
    try:
        d.get(url)
        time.sleep(6)
        if debug:
            print(f"[info] page = {d.current_url}", file=sys.stderr)

        for i in range(1, attempts + 1):
            if i > 1:
                print(f"[info] 第 {i}/{attempts} 次重试", file=sys.stderr)
                d.execute_script(RESET_JS)
                time.sleep(2)
            token = _one_attempt(d, sitekey, timeout, debug)
            if token:
                print(f"[info] token = {len(token)} chars", file=sys.stderr)
                return token
        return ""
    finally:
        d.quit()


def main():
    ap = argparse.ArgumentParser(description="取 Cloudflare Turnstile token")
    ap.add_argument("--url", required=True, help="同源页面 URL")
    ap.add_argument("--sitekey", required=True, help="Turnstile sitekey（0x4AAAA...）")
    ap.add_argument("--proxy", default=None, help="如 socks5://127.0.0.1:10807")
    ap.add_argument("--out", default=None, help="token 写到这个文件")
    ap.add_argument("--timeout", type=int, default=90, help="单次尝试的等待秒数")
    ap.add_argument("--attempts", type=int, default=3)
    ap.add_argument("--debug", action="store_true")
    args = ap.parse_args()

    token = get_token(args.url, args.sitekey, proxy=args.proxy,
                      timeout=args.timeout, attempts=args.attempts, debug=args.debug)
    if not token:
        print("[FAIL] 没拿到 token（换住宅出口，或稍后再试）", file=sys.stderr)
        return 1
    if args.out:
        with open(args.out, "w") as fh:
            fh.write(token)
        print(f"[ok] token {len(token)} chars → {args.out}")
    else:
        print(token)
    return 0


if __name__ == "__main__":
    sys.exit(main())
