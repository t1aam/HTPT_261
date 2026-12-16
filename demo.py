"""Kịch bản demo theo barem MI4304 (slide 12-13). Chạy agent ở một cửa sổ khác trước:
    python travel_agent.py run --register

Dùng:  python demo.py <kịch bản>
  health    M2/M3 Connect+Discover : /health, trạng thái trên Registry, Agent Card
  plan      M5 Coordinate          : gửi yêu cầu qua Broker -> agent phối hợp news agent + Open-Meteo + RSS,
                                     rồi dựng lại đường đi của request từ log (trace_id)
  dup       M6 Duplicate           : gửi 2 lần CÙNG message_id -> chỉ xử lý 1 lần, 1 response
  peerdown  M6 Agent down          : news agent ưu tiên số 1 "chết" -> timeout -> failover sang nguồn kế tiếp
  apidown   M6 Fault + stale       : Open-Meteo sập -> circuit breaker -> memory cũ -> khí hậu nội bộ
  learn     M4 Learn               : agent khác dạy kiến thức -> memory có nguồn/version/TTL; xung đột version
  offline   M6 Agent down (broker) : hướng dẫn tắt agent, gửi tin, bật lại -> vẫn nhận và trả lời
  crash     WAL / recovery         : agent chết GIỮA LÚC xử lý (tin đã ACK) -> bật lại tự xử lý tiếp từ inbox
  deadline  Timeout budget         : tin đến muộn (quá deadline) -> bỏ qua; deadline gấp -> trả bản rút gọn kịp giờ
  conflict  Consistency            : 2 nguồn thời tiết mâu thuẫn -> phát hiện + hòa giải theo hướng an toàn
  converge  Lamport / ordering     : cùng các cập nhật tri thức đến theo thứ tự khác nhau -> cùng kết quả
  trace ID                         : dựng lại đường đi của một request bất kỳ từ log
"""

import json
import os
import sys
import threading
import time
import urllib.request
import uuid
from datetime import datetime

SCENARIO = sys.argv[1] if len(sys.argv) > 1 else ""
if SCENARIO == "peerdown":
    os.environ.setdefault("DELEGATE_TIMEOUT", "4")      # chờ ngắn cho demo

import config                     # noqa: E402  (phải sau khi đặt biến môi trường)
from broker_client import Broker  # noqa: E402

LOG = os.path.join(config.LOG_DIR, "travel_agent.jsonl")
TEXT_PLAN = "Lên lịch trình Đà Nẵng 3 ngày cho 2 người, ngân sách 9 triệu"


def title(s):
    print("\n" + "=" * 78 + "\n" + s + "\n" + "=" * 78)


def client():
    c = Broker(agent_id=config.AGENT_ID + "_client")
    c.start()
    time.sleep(1)
    return c


def show_trace(trace_id):
    """Dựng lại request end-to-end từ log JSON (mọi tiến trình cùng ghi logs/travel_agent.jsonl)."""
    keep = ("frm", "to", "type", "capability", "status", "provider", "source", "destination", "duplicate",
            "latency_ms", "attempt", "error", "found", "articles", "timeout_s", "reason", "result", "lamport",
            "durable", "late_s", "values", "decision", "sources", "pending", "backoff_s")
    rows = []
    with open(LOG, encoding="utf-8") as f:
        for line in f:
            try:
                r = json.loads(line)
            except ValueError:
                continue
            if r.get("trace_id") == trace_id:
                rows.append(r)
    title("TRACE %s  (%d sự kiện)" % (trace_id, len(rows)))
    t0 = None
    for r in sorted(rows, key=lambda r: r["ts"]):
        sec = datetime.fromisoformat(r["ts"].replace("Z", "+00:00")).timestamp()
        t0 = t0 or sec
        info = " ".join("%s=%s" % (k, str(r[k])[:70]) for k in keep if k in r)
        print("+%6.2fs  %-20s %s" % (sec - t0, r["event"], info))


def ask_over_broker(c, payload, trace_id, timeout=90):
    env = c.request(config.AGENT_ID, payload, timeout=timeout, trace_id=trace_id,
                    conversation_id="conv-demo-" + trace_id[-8:])
    p = env.get("payload", {})
    print("Từ %s | status=%s | capability=%s | nguồn=%s" % (env.get("from"), p.get("status"),
                                                            p.get("capability"), p.get("sources")))
    out = p.get("output") or {}
    if out.get("degraded") or out.get("delegation_errors"):
        print("degraded=%s | lỗi đã xử lý: %s" % (out.get("degraded"), out.get("delegation_errors")))
    print("-" * 78 + "\n" + (p.get("answer") or json.dumps(p, ensure_ascii=False)[:1500]))
    return p


# ------------------------------------------------------------------ kịch bản
def health():
    import registry_client
    title("M2/M3: agent là network service độc lập, ONLINE trên Registry")
    try:
        with urllib.request.urlopen("http://127.0.0.1:%d/health" % config.HTTP_PORT, timeout=5) as r:
            print("/health:", r.read().decode())
    except Exception as err:
        print("/health lỗi (agent chưa chạy?):", err)
    print("Registry status:", registry_client.status_of(config.AGENT_ID))
    card = config.agent_card()
    print("Agent Card: id=%s domain=%s capabilities=%s endpoint=%s" % (
        card.get("agent_id"), card.get("domain"), card.get("capabilities"), card.get("endpoint")))


def plan():
    c = client()
    trace = uuid.uuid4().hex
    title("M5: yêu cầu qua Broker -> Travel Agent phối hợp các nguồn (song song, có failover)")
    print("Gửi:", TEXT_PLAN)
    ask_over_broker(c, {"text": TEXT_PLAN}, trace)
    time.sleep(1)
    show_trace(trace)


def dup():
    c = client()
    mid = str(uuid.uuid4())
    trace = uuid.uuid4().hex
    title("M6 Duplicate: gửi 2 lần cùng message_id=%s" % mid)
    waiter = {"event": threading.Event(), "reply": None}
    with c._lock:
        c._waiters[mid] = waiter
    payload = {"capability": "travel_budget_estimate", "input": {"destination": "phu_quoc", "days": 4, "people": 2}}
    sent, post = {}, c._post_auth

    def keep(url, body, *args, **kw):                    # giữ lại nguyên gói tin đã gửi
        if url.endswith("/send") and body.get("message_id") == mid:
            sent.update(body)
        return post(url, body, *args, **kw)

    c._post_auth = keep
    _, body = c.send(config.AGENT_ID, payload, "request", trace_id=trace, message_id=mid)
    print("Lần gửi 1 -> broker trả: %s" % body)
    # Mạng chập chờn nên gửi lại: đúng gói cũ (cùng timestamp, lamport), không phải gói mới trùng id (broker trả 409)
    status, body = post(c.url + "/send", sent, trace)
    print("Lần gửi 2 (y hệt) -> HTTP %s, broker trả: %s" % (status, body))
    if waiter["event"].wait(60):
        p = waiter["reply"]["payload"]
        print("Nhận 1 response: status=%s, answer=%s" % (p.get("status"), (p.get("answer") or "")[:160]))
    else:
        print("Không nhận được response trong 60s")
    time.sleep(3)
    show_trace(trace)
    print("\n=> Dù gửi trùng, agent chỉ xử lý MỘT lần (broker dedup + agent lọc theo message_id),"
          " response có id xác định (uuid5) nên gửi lại cũng không sinh bản thứ hai.")


def peerdown():
    import planner
    import registry_client
    ghost = {"agent_id": "team_99_ghost", "endpoint": "https://pull.invalid", "status": "online"}
    real = registry_client.discover_any

    def discover(caps, domain=None):                   # provider ưu tiên số 1 là agent đã chết
        found = []
        try:
            found = real(caps, domain)
        except Exception:
            pass
        return ([ghost] + found) if domain == "news" else found
    registry_client.discover_any = discover
    c = client()
    trace = uuid.uuid4().hex
    title("M6 Agent down: news provider #1 (team_99_ghost) không trả lời, timeout %.0fs" % config.DELEGATE_TIMEOUT)
    r = planner.handle_request({"text": TEXT_PLAN}, planner.Ctx(c, trace, None, "demo"))
    out = r.get("output") or {}
    print("status=%s | nguồn=%s\nlỗi đã xử lý: %s" % (r["status"], r["sources"], out.get("delegation_errors")))
    show_trace(trace)


def apidown():
    import external
    import knowledge as kb
    import memory
    import planner
    dest = kb.get_destination("sa_pa")
    key = "weather:" + dest["id"]
    ctx = planner.Ctx(None, uuid.uuid4().hex, None, "demo")
    title("M6 Fault: Open-Meteo sập -> circuit breaker -> memory cũ (stale) -> khí hậu nội bộ")

    def step(msg):
        w = planner.get_weather(dest, ctx)
        print("%-46s -> status=%-8s nguồn=%s" % (msg, w["status"], w.get("source")))

    os.environ.pop("FAULT_BLOCK", None)
    data = memory._load()
    data.pop(key, None)
    memory._save(data)
    step("1. Bình thường (không có weather agent)")
    data = memory._load()
    if key in data:                                   # cho bản cache "già" đi -> stale
        data[key]["timestamp"] -= 10 * 3600
        memory._save(data)
    os.environ["FAULT_BLOCK"] = "open-meteo"
    step("2. Open-Meteo sập, cache đã hết hạn")
    step("3. Sập tiếp -> breaker mở")
    print("   breaker:", external.breaker_state())
    step("4. Breaker đang mở -> không gọi lại API")
    data = memory._load()
    data.pop(key, None)
    memory._save(data)
    step("5. Không còn cache -> khí hậu nội bộ")
    os.environ.pop("FAULT_BLOCK", None)
    print("\n=> Không lần nào agent lỗi theo; mỗi câu trả lời ghi rõ nguồn và mức suy giảm (status).")


def learn():
    c = client()
    title("M4 Learn: agent khác dạy kiến thức -> persistent memory có provenance + xử lý xung đột")
    key = "weather:demo_learn_" + uuid.uuid4().hex[:4]
    msgs = [("v2, confidence 0.9", {"key": key, "content": {"condition": "sương mù", "temp_c": 12},
                                     "confidence": 0.9, "ttl": 1800, "version": 2}),
            ("v1 (cũ hơn) gửi sau", {"key": key, "content": {"condition": "nắng", "temp_c": 25},
                                       "confidence": 0.95, "ttl": 1800, "version": 1}),
            ("v3 (mới hơn)", {"key": key, "content": {"condition": "mưa phùn", "temp_c": 14},
                              "confidence": 0.7, "ttl": 1800, "version": 3})]
    for label, inp in msgs:
        env = c.request(config.AGENT_ID, {"capability": "share_knowledge", "input": inp}, timeout=30)
        out = env["payload"].get("output", {})
        item = out.get("item", {})
        print("%-22s -> %-28s đang giữ: %s (v%s, từ %s)" % (label, out.get("result"), item.get("content"),
                                                            item.get("version"), item.get("source_agent")))
    print("\n=> Giữ bản version cao hơn; cùng version thì giữ confidence cao hơn; hết TTL coi là stale.")


def crash():
    title("WAL + recovery: tin đã ghi đĩa và ACK, agent chết giữa lúc xử lý -> bật lại tự làm tiếp")
    print("Agent ghi tin vào inbox (SQLite) rồi mới ACK, nên Broker coi như đã giao xong.")
    print("1) Cửa sổ này gửi yêu cầu rồi chờ tối đa 240s.")
    print("2) Ngay khi thấy 'ĐÃ GỬI' (agent đang xử lý ~15s): tắt agent (Ctrl+C hoặc End task).")
    print("3) Bật lại agent: log có 'inbox.recover pending=1', agent xử lý tiếp và trả lời.")
    c = client()
    trace = uuid.uuid4().hex
    print("ĐÃ GỬI (trace %s)" % trace)
    try:
        ask_over_broker(c, {"text": "Lên lịch trình Hội An 2 ngày cho 2 người"}, trace, timeout=240)
    except Exception as err:
        print("Không nhận được:", err)
    show_trace(trace)


def deadline():
    from broker_client import deadline_iso
    c = client()
    title("Deadline 1: tin đến khi bên gọi đã thôi chờ (deadline đã qua 30s) -> agent không tốn GPU xử lý")
    trace = uuid.uuid4().hex
    p = ask_over_broker(c, {"text": TEXT_PLAN, "deadline": deadline_iso(-30)}, trace, timeout=30)
    time.sleep(1)
    show_trace(trace)
    title("Deadline 2: bên gọi chỉ chờ 6s -> agent chia ngân sách thời gian cho các bước con, bỏ bước viết văn")
    trace = uuid.uuid4().hex
    t0 = time.time()
    try:
        p = ask_over_broker(c, {"text": TEXT_PLAN}, trace, timeout=6)
        print("\n=> Trả lời sau %.1fs (trong hạn 6s)." % (time.time() - t0))
    except Exception as err:
        print("Không kịp:", err)
    time.sleep(1)
    show_trace(trace)


def conflict():
    import planner
    import registry_client
    sim = {"agent_id": "team_13_weather_sim", "endpoint": "https://pull.invalid", "status": "ONLINE",
           "capabilities": ["weather_forecast"]}
    real_discover, real_invoke = registry_client.discover_any, planner._invoke_provider

    def discover(caps, domain=None):
        return [sim] if domain == "weather" else real_discover(caps, domain)

    def invoke(provider, body, ctx):
        if provider["agent_id"] == sim["agent_id"]:      # agent thời tiết giả lập: báo mưa lớn
            from datetime import date, timedelta
            return {"city": "Đà Lạt", "summary": "Mưa lớn kéo dài, có giông",
                    "daily": [{"date": (date.today() + timedelta(days=i)).isoformat(), "desc": "mưa to",
                               "tmin": 14, "tmax": 18, "rain_prob": 90, "rain_mm": 25, "rainy": True}
                              for i in range(3)]}
        return real_invoke(provider, body, ctx)
    registry_client.discover_any, planner._invoke_provider = discover, invoke
    import knowledge as kb
    import memory
    data = memory._load()
    data.pop("weather:da_lat", None)
    memory._save(data)
    title("Consistency: 2 nguồn thời tiết độc lập cho kết quả trái ngược nhau")
    trace = uuid.uuid4().hex
    r = planner.handle_request({"text": "Thời tiết Đà Lạt 3 ngày tới thế nào"}, planner.Ctx(None, trace, None, "demo"))
    w = (r.get("output") or {}).get("weather") or {}
    print("Nguồn chính: %s | đối chiếu: %s" % (w.get("source"), w.get("conflict") or w.get("consensus")
                                                or w.get("cross_check")))
    print("-" * 78 + "\n" + (r.get("answer") or ""))
    show_trace(trace)
    print("\n=> Đọc từ 2 nguồn rồi hòa giải: lệch nhau thì chọn phương án an toàn (coi như mưa) và nói rõ.")


def converge():
    c = client()
    title("Lamport: hai agent dạy cùng một khóa (cùng version), tin đến theo thứ tự khác nhau")
    a = {"content": {"gia_ve_cap_treo": "250.000đ"}, "version": 2, "lamport": 40, "confidence": 0.9}
    b = {"content": {"gia_ve_cap_treo": "300.000đ"}, "version": 2, "lamport": 57, "confidence": 0.6}
    for order, seq in (("A rồi B", (a, b)), ("B rồi A", (b, a))):
        key = "price:ba_na:" + uuid.uuid4().hex[:4]
        for inp in seq:
            env = c.request(config.AGENT_ID, {"capability": "share_knowledge", "input": dict(inp, key=key)},
                            timeout=30)
            out = env["payload"].get("output", {})
        item = out.get("item", {})
        print("%-8s -> kết quả cuối: %s (lamport %s, confidence %s)" % (order, item.get("content"),
                                                                    item.get("lamport"), item.get("confidence")))
    print("\n=> Cùng version thì bản có lamport lớn hơn (xảy ra sau theo nhân quả) thắng, KHÔNG dựa vào giờ máy"
          "\n   (giờ các máy lệch nhau). Thứ tự (version, lamport, confidence, agent_id) là toàn phần nên mọi"
          "\n   thứ tự đến đều cho cùng kết quả -> các bản sao tri thức hội tụ.")


def offline():
    title("M6: agent tạm offline, Broker giữ tin, agent bật lại vẫn xử lý")
    print("1) Ở cửa sổ agent: bấm Ctrl+C để tắt agent.")
    print("2) Cửa sổ này đang gửi yêu cầu và chờ tối đa 180s...")
    print("3) Trong lúc chờ: bật lại agent (python travel_agent.py run --register).")
    c = client()
    trace = uuid.uuid4().hex
    try:
        ask_over_broker(c, {"text": "Gợi ý đi đâu tháng 3, khoảng 5 triệu"}, trace, timeout=180)
    except Exception as err:
        print("Không nhận được:", err)
    show_trace(trace)


if __name__ == "__main__":
    fn = {"health": health, "plan": plan, "dup": dup, "peerdown": peerdown, "apidown": apidown,
          "learn": learn, "offline": offline, "crash": crash, "deadline": deadline, "conflict": conflict,
          "converge": converge}.get(SCENARIO)
    if SCENARIO == "trace" and len(sys.argv) > 2:
        show_trace(sys.argv[2])
    elif fn:
        fn()
    else:
        print(__doc__)
    sys.stdout.flush()
    os._exit(0)          # thoát ngay, không chờ luồng poll broker của client
