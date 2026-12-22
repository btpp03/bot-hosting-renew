#!/usr/bin/env python3
"""Fetch the home-exit subscription (base64 vless list) -> sing-box config.

One socks inbound per node on 127.0.0.1:10801.. (10 nodes).
Env: SUBS_URL (the subscription link), OUT (default sb.json)
"""
import base64
import json
import os
import re
import sys
import urllib.request

UA = "v2rayN/6.0"
SUBS_URL = os.environ.get("SUBS_URL", "").strip()
OUT = os.environ.get("OUT", "sb.json")

if not SUBS_URL:
    sys.exit("SUBS_URL env missing")

req = urllib.request.Request(SUBS_URL, headers={"User-Agent": UA})
raw = urllib.request.urlopen(req, timeout=30).read()
text = raw.decode("utf-8", "replace").strip()
if "://" not in text:
    try:
        text = base64.b64decode(text + "=" * (-len(text) % 4)).decode("utf-8", "replace")
    except Exception as e:
        sys.exit("subscription decode failed: %s" % e)

links = [l.strip() for l in text.splitlines() if l.strip().startswith("vless://")]
if not links:
    sys.exit("no vless links in subscription (got %d chars)" % len(text))

inbounds, outbounds, rules = [], [], []
for i, link in enumerate(links):
    body = link.split("://", 1)[1]
    uuid_, rest = body.split("@", 1)
    hostport = rest.split("?", 1)[0].split("#", 1)[0]
    host, port = hostport.rsplit(":", 1)
    tag = "n%d" % i
    inbounds.append({"type": "socks", "tag": "in%d" % i, "listen": "127.0.0.1",
                     "listen_port": 10801 + i})
    outbounds.append({"type": "vless", "tag": tag, "server": host,
                      "server_port": int(port), "uuid": uuid_.strip(),
                      "packet_encoding": "xudp"})
    rules.append({"inbound": ["in%d" % i], "outbound": tag})
outbounds.append({"type": "direct", "tag": "direct"})
cfg = {"log": {"level": "warn"}, "inbounds": inbounds, "outbounds": outbounds,
       "route": {"rules": rules}}
json.dump(cfg, open(OUT, "w"), indent=1)
print("wrote %s: %d nodes, socks 10801..%d" % (OUT, len(links), 10800 + len(links)))
