"""In vai trò 2 bản sao (cổng 8010, 8011) + trạng thái trên Registry mỗi khi có thay đổi.
    python tools_watch_replicas.py [số_giây]
"""
import json
import sys
import time
import urllib.request

import config

PORTS = (8010, 8011)


def role(port):
    try:
        with urllib.request.urlopen("http://127.0.0.1:%d/health" % port, timeout=2) as r:
            h = json.loads(r.read())
        rp = h.get("replica") or {}
        return "%s(%s)" % (rp.get("role", "single"), rp.get("name", ""))
    except Exception:
        return "down"


def registry():
    try:
        with urllib.request.urlopen("%s/v1/agents/%s" % (config.REGISTRY_URL, config.AGENT_ID), timeout=4) as r:
            c = json.loads(r.read())
        desc = c.get("description") or ""
        tag = desc[desc.index("[replica "):] if "[replica " in desc else "-"
        return "%s card=%s" % (c.get("status"), tag)
    except Exception as err:
        return "? (%s)" % str(err)[:40]


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    end = time.time() + float(sys.argv[1] if len(sys.argv) > 1 else 120)
    last, t0 = None, time.time()
    while time.time() < end:
        cur = "8010=%s  8011=%s  registry=%s" % (role(8010), role(8011), registry())
        if cur != last:
            print("+%5.1fs  %s" % (time.time() - t0, cur), flush=True)
            last = cur
        time.sleep(2)
