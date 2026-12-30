"""Hỏi một agent bất kỳ trong lớp MI4304 qua Message Broker, từ máy nào có Python 3 (không cần cài thêm gì).

    python hoi_agent.py                                    hỏi qua lại nhom_09_travel, gõ 'exit' để thoát
    python hoi_agent.py "Đi Đà Lạt 3 ngày 2 người 6 triệu" hỏi một câu
    python hoi_agent.py --to team_08_food "Món ngon Huế"   hỏi agent nhóm khác
    python hoi_agent.py --to nhom_09_travel --json '{"capability": "travel_plan", "input": {"destination": "da_lat", "days": 3}}'
    python hoi_agent.py --list                             xem agent nào đang ONLINE trên Registry

Script tự đặt cho mình một ID tạm (tester_xxxx), gửi request tới agent, rồi chờ response có reply_to khớp.
Agent phải đang ONLINE và đang nhận tin từ Broker thì mới trả lời.
"""

import argparse
import json
import sys
import time
import urllib.parse
import urllib.request
import uuid
from datetime import datetime, timedelta, timezone

BROKER = "http://103.81.84.102:8080"
REGISTRY = "https://103-180-134-53.sslip.io"
DEFAULT_AGENT = "nhom_09_travel"
ME = "tester_" + uuid.uuid4().hex[:6]

try:
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stdin.reconfigure(encoding="utf-8")
except Exception:
    pass


def now_iso(seconds=0):
    return (datetime.now(timezone.utc) + timedelta(seconds=seconds)).isoformat().replace("+00:00", "Z")


def post(path, body):
    req = urllib.request.Request(BROKER + path, data=json.dumps(body, ensure_ascii=False).encode("utf-8"),
                                 headers={"Content-Type": "application/json"}, method="POST")
    with urllib.request.urlopen(req, timeout=15) as r:
        return json.loads(r.read() or b"{}")


def ask(agent, payload, wait_s):
    """Gửi request tới agent, trả (payload response, số giây chờ) hoặc (None, số giây) nếu hết giờ."""
    mid = str(uuid.uuid4())
    payload = dict(payload, deadline=now_iso(wait_s))
    post("/send", {"message_id": mid, "from": ME, "to": agent, "type": "request", "timestamp": now_iso(),
                   "conversation_id": "test-" + ME, "payload": payload})
    t0 = time.time()
    while time.time() - t0 < wait_s:
        q = urllib.parse.urlencode({"agent_id": ME, "wait": 20, "limit": 10})
        with urllib.request.urlopen("%s/receive?%s" % (BROKER, q), timeout=35) as r:
            msgs = json.loads(r.read() or b"[]")
        for m in msgs:
            post("/messages/%s/ack" % m["message_id"], {"agent_id": ME, "status": "success"})
            if m.get("reply_to") == mid:
                return m.get("payload"), time.time() - t0
    return None, time.time() - t0


def show(agent, payload, wait_s):
    print("... đang hỏi %s (ID của bạn: %s)" % (agent, ME))
    p, sec = ask(agent, payload, wait_s)
    if p is None:
        print("Không nhận được trả lời sau %ds (agent có thể offline hoặc không nhận tin từ Broker)." % wait_s)
        return
    if isinstance(p, dict) and p.get("answer"):
        print("\n" + p["answer"])
        print("\n[%.1fs | status=%s | capability=%s | nguồn=%s]" % (
            sec, p.get("status"), p.get("capability"), ", ".join(p.get("sources") or [])))
    else:
        print("\n" + json.dumps(p, ensure_ascii=False, indent=2))
        print("\n[%.1fs]" % sec)


def list_online():
    with urllib.request.urlopen(REGISTRY + "/v1/agents", timeout=15) as r:
        agents = json.loads(r.read() or b"[]")
    if not agents:
        print("Không có agent nào ONLINE.")
    for a in agents:
        print("%-24s %-10s %s" % (a.get("agent_id"), a.get("status"), ", ".join(a.get("capabilities") or [])))


def main():
    ap = argparse.ArgumentParser(description="Hỏi agent qua Broker của lớp MI4304")
    ap.add_argument("text", nargs="*", help="câu hỏi (bỏ trống để hỏi qua lại)")
    ap.add_argument("--to", default=DEFAULT_AGENT, help="agent_id cần hỏi (mặc định %s)" % DEFAULT_AGENT)
    ap.add_argument("--json", help="payload JSON gửi nguyên văn, thay cho câu hỏi")
    ap.add_argument("--wait", type=int, default=90, help="số giây chờ trả lời (mặc định 90)")
    ap.add_argument("--list", action="store_true", help="liệt kê agent ONLINE trên Registry")
    a = ap.parse_args()
    if a.list:
        return list_online()
    if a.json:
        return show(a.to, json.loads(a.json), a.wait)
    if a.text:
        return show(a.to, {"text": " ".join(a.text)}, a.wait)
    print("Hỏi %s. Gõ exit để thoát." % a.to)
    while True:
        try:
            q = input("\nBạn> ").strip()
        except (EOFError, KeyboardInterrupt):
            break
        if q.lower() in ("exit", "quit", "thoat", "thoát"):
            break
        if q:
            show(a.to, {"text": q}, a.wait)


if __name__ == "__main__":
    main()
