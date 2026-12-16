"""Hỏi Travel Agent (nhom_09_travel) qua Message Broker của lớp, từ BẤT KỲ máy nào có Python 3.

    python hoi_agent.py                 (hỏi qua lại, gõ 'exit' để thoát)
    python hoi_agent.py "Đi Đà Lạt 3 ngày 2 người 6 triệu"

Không cần cài thêm gì. Script tự đặt cho mình một ID tạm (tester_xxxx), gửi câu hỏi tới
nhom_09_travel, rồi chờ câu trả lời (lập lịch trình mất ~10-20 giây).
"""

import json
import sys
import time
import urllib.parse
import urllib.request
import uuid
from datetime import datetime, timedelta, timezone

BROKER = "http://103.81.84.102:8080"
AGENT = "nhom_09_travel"
ME = "tester_" + uuid.uuid4().hex[:6]
WAIT_S = 90

try:
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stdin.reconfigure(encoding="utf-8")
except Exception:
    pass


def post(path, body):
    req = urllib.request.Request(BROKER + path, data=json.dumps(body, ensure_ascii=False).encode("utf-8"),
                                 headers={"Content-Type": "application/json"}, method="POST")
    with urllib.request.urlopen(req, timeout=15) as r:
        return json.loads(r.read() or b"{}")


def ask(text):
    mid = str(uuid.uuid4())
    deadline = (datetime.now(timezone.utc) + timedelta(seconds=WAIT_S)).isoformat().replace("+00:00", "Z")
    post("/send", {"message_id": mid, "from": ME, "to": AGENT, "type": "request",
                   "timestamp": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
                   "conversation_id": "test-" + ME, "payload": {"text": text, "deadline": deadline}})
    t0 = time.time()
    while time.time() - t0 < WAIT_S:
        q = urllib.parse.urlencode({"agent_id": ME, "wait": 20, "limit": 10})
        with urllib.request.urlopen("%s/receive?%s" % (BROKER, q), timeout=35) as r:
            msgs = json.loads(r.read() or b"[]")
        for m in msgs:
            post("/messages/%s/ack" % m["message_id"], {"agent_id": ME, "status": "success"})
            if m.get("reply_to") == mid:
                return m.get("payload") or {}, time.time() - t0
    return None, time.time() - t0


def show(text):
    print("... đang hỏi %s (ID của bạn: %s)" % (AGENT, ME))
    p, sec = ask(text)
    if p is None:
        print("Không nhận được trả lời sau %ds (agent có thể đang offline)." % WAIT_S)
        return
    print("\n" + (p.get("answer") or json.dumps(p, ensure_ascii=False, indent=2)))
    print("\n[%.1fs | status=%s | capability=%s | nguồn=%s]" % (sec, p.get("status"), p.get("capability"),
                                                                ", ".join(p.get("sources") or [])))


if __name__ == "__main__":
    if len(sys.argv) > 1:
        show(" ".join(sys.argv[1:]))
        sys.exit(0)
    print("Hỏi Travel Agent nhóm 9. Ví dụ: 'Đi Đà Lạt 3 ngày 2 người 6 triệu', 'Thời tiết Sa Pa tuần này',"
          " 'Tháng 3 nên đi đâu với 5 triệu'. Gõ exit để thoát.")
    while True:
        try:
            q = input("\nBạn> ").strip()
        except (EOFError, KeyboardInterrupt):
            break
        if q.lower() in ("exit", "quit", "thoat", "thoát"):
            break
        if q:
            show(q)
