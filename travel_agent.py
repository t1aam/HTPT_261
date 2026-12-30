"""Travel Agent - điểm chạy chính.

Lệnh:
  python travel_agent.py run [--register]   chạy agent: kéo tin từ Broker + HTTP server local
                                            (--register: tự register/heartbeat Registry, thay Companion)
  python travel_agent.py run --register --replica
                                            chạy dạng bản sao active-passive (xem replica.py): chạy 2 bản,
                                            bản thứ 2 trên cùng máy đặt PORT=8011 và STATE_DIR=data/replica2
  python travel_agent.py ask "<câu hỏi>"     hỏi trực tiếp (không qua broker nhận, vẫn delegate)
  python travel_agent.py chat               hỏi qua lại liên tục trong terminal (đừng chạy song song với run)
  python travel_agent.py send <to> "<câu>"   gửi request qua Broker và CHỜ response (client test)
  python travel_agent.py discover <cap>     tìm agent theo capability trong Registry
  python travel_agent.py card               in Agent Card để dán vào Dashboard Registry
  python travel_agent.py status             xem trạng thái agent của mình trên Registry
  python travel_agent.py auth               kiểm tra đổi client_secret lấy JWT ở Identity (không in token)
  python travel_agent.py peer <to> "<câu>"   nhờ agent đang chạy hỏi agent nhóm khác qua Broker
  python travel_agent.py quota              Gemini đã dùng bao nhiêu lượt, đang dùng Gemini hay Qwen
  python travel_agent.py inbox              thống kê inbox bền vững + các tin dead-letter

HTTP (mặc định http://127.0.0.1:8010):
  GET  /health   -> 200 khi sẵn sàng (Companion của Team 1 dùng URL này)
  GET  /card     -> Agent Card
  GET  /memory   -> persistent memory
  POST /invoke   -> {"capability": "...", "input": {...}} hoặc {"text": "..."}
"""

import json
import signal
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import config
import gemini_quota
import lamport
import llm
import memory
import planner
import registry_client
from broker_client import Broker, parse_deadline
from inbox import Inbox
from obs import log_event

try:
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stderr.reconfigure(encoding="utf-8")
except Exception:
    pass

BROKER = Broker()
STARTED = time.time()
REPLICA = None


# ------------------------------------------------------------------ broker handler
def on_broker_message(env, trace_id):
    if env.get("type") != "request":
        log_event("broker.ignore", type=env.get("type"), message_id=env["message_id"])
        return
    payload = env.get("payload") or {}
    deadline = parse_deadline(payload.get("deadline")) if isinstance(payload, dict) else None
    ctx = planner.Ctx(BROKER, trace_id or uuid.uuid4().hex,
                      env.get("conversation_id") or "conv-" + env["message_id"], env.get("from"),
                      deadline=deadline, lamport=payload.get("lamport") if isinstance(payload, dict) else None)
    if deadline and time.time() > deadline:
        # Bên gọi đã thôi chờ (tin đến muộn, vd. agent vừa offline) -> không tốn GPU xử lý nữa,
        # chỉ báo lại ngắn gọn để trace của họ có kết thúc rõ ràng.
        log_event("request.expired", message_id=env["message_id"], frm=env.get("from"),
                  late_s=round(time.time() - deadline, 1), trace_id=ctx.trace_id)
        BROKER.reply(env, {"agent_id": config.AGENT_ID, "status": "expired",
                           "error": "Yêu cầu đến sau deadline của bên gọi, đã bỏ qua"}, trace_id=ctx.trace_id)
        return
    try:
        result = planner.handle_request(payload, ctx)
    except Exception as err:      # lỗi nghiệp vụ: báo lại cho người hỏi thay vì để broker gửi lại mãi
        log_event("request.error", error=repr(err), message_id=env["message_id"])
        result = {"agent_id": config.AGENT_ID, "status": "error", "error": str(err)}
    # Lỗi khi GỬI response sẽ ném ra -> ACK failed -> broker giao lại -> thử lại.
    BROKER.reply(env, result, trace_id=ctx.trace_id)


BROKER.handler = on_broker_message


# ------------------------------------------------------------------ HTTP server
class Http(BaseHTTPRequestHandler):
    def _send(self, code, obj):
        data = json.dumps(obj, ensure_ascii=False, indent=2).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        if self.path == "/health":
            ok = BROKER.connected or (REPLICA is not None and REPLICA.role == "STANDBY")
            self._send(200 if ok else 503, {
                "status": "ok" if ok else "degraded", "agent_id": config.AGENT_ID,
                "broker_connected": BROKER.connected, "broker_error": BROKER.last_poll_error,
                "broker_auth": "jwt" if BROKER.auth else "none", "llm_model": llm.active_model(),
                "answer_model": llm.answer_model(), "nlu_model": config.NLU_MODEL,
                "gemini_quota": gemini_quota.info(),
                "inbox": BROKER.inbox.stats() if BROKER.inbox else None,
                "replica": REPLICA.info() if REPLICA else None,
                "lamport": lamport.now(),
                "uptime_s": int(time.time() - STARTED)})
        elif self.path == "/card":
            self._send(200, config.agent_card())
        elif self.path == "/memory":
            self._send(200, memory.all_items())
        else:
            self._send(404, {"error": "not found"})

    def do_POST(self):
        if self.path == "/peer":                   # chỉ nghe ở HTTP_HOST (mặc định 127.0.0.1): gọi từ máy này
            return self._peer()
        if self.path != "/invoke":
            return self._send(404, {"error": "not found"})
        try:
            body = json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0))) or b"{}")
        except ValueError:
            return self._send(400, {"error": "invalid json"})
        trace = self.headers.get("X-Trace-Id") or uuid.uuid4().hex
        result = planner.handle_request(body, planner.Ctx(BROKER, trace, "conv-" + trace, "http"))
        code = 400 if result.get("status") == "error" and "supported" in result else 200
        self._send(code, result)

    def _peer(self):
        """Agent đang chạy gửi request tới agent nhóm khác qua Broker và chờ response (dùng để thử phối hợp)."""
        try:
            body = json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0))) or b"{}")
            to, payload = body["to"], body.get("payload") or {"text": body["text"]}
        except (ValueError, KeyError, TypeError):
            return self._send(400, {"error": 'cần {"to": "<agent_id>", "text": "..."} hoặc "payload": {...}'})
        trace = uuid.uuid4().hex
        t0 = time.time()
        try:
            env = BROKER.request(to, payload, timeout=float(body.get("timeout", 45)),
                                 conversation_id="peer-" + trace[:8], trace_id=trace)
        except Exception as err:
            return self._send(504, {"to": to, "error": str(err), "trace_id": trace,
                                    "waited_s": round(time.time() - t0, 1)})
        self._send(200, {"to": to, "from": env.get("from"), "trace_id": trace, "latency_s": round(time.time() - t0, 1),
                         "payload": env.get("payload")})

    def log_message(self, *args):
        pass


# ------------------------------------------------------------------ commands
def warm_models():
    """Nạp cả model NLU lẫn model viết câu trả lời (7B nạp lần đầu mất ~10s, vượt ngân sách 12s)."""
    llm.chat([{"role": "user", "content": "hi"}], max_tokens=1)
    writer = llm.answer_model()
    if llm.is_gemini(writer):                    # API ngoài không cần nạp; nạp sẵn model local dự phòng
        writer = llm._local_answer_model(config.ANSWER_LOCAL_MODEL)
    if writer and writer != llm.active_model():
        llm.chat([{"role": "user", "content": "hi"}], max_tokens=1, model=writer, timeout=90)
    try:
        import retrieval
        retrieval.warm()                         # nạp chỉ mục RAG + model embedding bge-m3
    except Exception as err:
        log_event("rag.warm.error", error=str(err)[:120])


def keep_warm():
    """Nạp model lúc khởi động rồi giữ Qwen trong GPU, để khi Gemini hết quota là chuyển sang được ngay."""
    while True:
        warm_models()
        time.sleep(20 * 60)


def cmd_run(register, replica=False):
    global REPLICA
    log_event("agent.start", broker=config.BROKER_URL, registry=config.REGISTRY_URL,
              http="http://%s:%d" % (config.HTTP_HOST, config.HTTP_PORT),
              llm_model=llm.active_model() or "none(rule-based)", replica=replica or None)
    BROKER.start_inbox(Inbox())
    BROKER.start(paused=replica)          # replica: bắt đầu ở STANDBY, chỉ leader mới kéo tin
    if llm.active_model():   # nạp model vào GPU trước để request đầu không chậm
        threading.Thread(target=keep_warm, daemon=True).start()
    server = ThreadingHTTPServer((config.HTTP_HOST, config.HTTP_PORT), Http)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    lifecycle = None
    stop = threading.Event()
    if register and replica:
        import replica as replica_mod
        lifecycle = registry_client.Lifecycle()
        REPLICA = replica_mod.Replica(BROKER, lifecycle)
        threading.Thread(target=REPLICA.run, args=(stop,), daemon=True).start()
    elif register:
        lifecycle = registry_client.Lifecycle()
        for i in range(30):                        # chờ broker kết nối rồi mới báo ONLINE
            if BROKER.connected:
                break
            time.sleep(1)
        lifecycle.start()

    signal.signal(signal.SIGINT, lambda *a: stop.set())
    try:
        while not stop.wait(1):
            pass
    finally:
        log_event("agent.stop")
        if lifecycle and (REPLICA is None or REPLICA.role == "LEADER"):
            lifecycle.stop()                  # standby không unregister (ID đang thuộc leader kia)
        server.shutdown()


def cmd_ask(text):
    # Dùng broker để delegate: cần poll để nhận response từ agent khác.
    BROKER.start()
    time.sleep(0.5)
    result = planner.handle_request({"text": text}, planner.Ctx(BROKER, uuid.uuid4().hex,
                                                                 None, "cli"))
    print("\n" + "=" * 70)
    print(result.get("answer"))
    print("=" * 70)
    print(json.dumps({k: result[k] for k in ("capability", "status", "sources", "llm") if k in result},
                     ensure_ascii=False))


def cmd_chat():
    """Hỏi qua lại liên tục trong terminal (vẫn delegate weather/news qua Broker)."""
    BROKER.start()
    if llm.active_model():
        print("Đang nạp model %s / %s ..." % (llm.active_model(), llm.answer_model() or "-"))
        warm_models()
    conv = "chat-" + uuid.uuid4().hex[:8]
    print("Travel Agent sẵn sàng. Gõ câu hỏi (vd: 'đi Đà Lạt 3 ngày 2 người 5 triệu'), 'exit' để thoát.")
    while True:
        try:
            text = input("\nBạn> ").strip()
        except (EOFError, KeyboardInterrupt):
            break
        if not text:
            continue
        if text.lower() in ("exit", "quit", "thoat", "thoát"):
            break
        t0 = time.time()
        try:
            result = planner.handle_request({"text": text},
                                            planner.Ctx(BROKER, uuid.uuid4().hex, conv, "cli"))
        except Exception as err:
            print("Lỗi: %s" % err)
            continue
        print("\nAgent> " + str(result.get("answer")))
        meta = {k: result[k] for k in ("capability", "status", "sources") if k in result}
        print("\n[%.1fs] %s" % (time.time() - t0, json.dumps(meta, ensure_ascii=False)))


def cmd_send(to, text):
    """Client test: gửi từ một agent_id phụ (<AGENT_ID>_client) rồi chờ response."""
    client = Broker(agent_id=config.AGENT_ID + "_client")
    client.start()
    time.sleep(1)
    if text.startswith("@"):                       # @file.json (PowerShell hay làm mất dấu ")
        with open(text[1:], encoding="utf-8-sig") as f:
            payload = json.load(f)
    elif text.strip().startswith("{"):
        payload = json.loads(text)
    else:
        payload = {"text": text}
    conv = "conv-" + str(uuid.uuid4())[:8]
    try:
        env = client.request(to, payload, timeout=90, conversation_id=conv)
    except Exception as err:
        sys.exit("Không nhận được trả lời: %s" % err)
    p = env.get("payload", {})
    print("\n" + "=" * 70)
    print("Từ %s (status=%s, capability=%s)" % (env.get("from"), p.get("status"), p.get("capability")))
    print(p.get("answer") or json.dumps(p, ensure_ascii=False, indent=2))
    print("=" * 70)


def cmd_peer(to, text):
    """Nhờ agent ĐANG CHẠY (lệnh run) hỏi agent nhóm khác, để câu hỏi đi ra từ chính ID của agent."""
    payload = json.loads(text) if text.strip().startswith("{") else {"text": text}
    body = json.dumps({"to": to, "payload": payload, "timeout": 45}, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request("http://127.0.0.1:%d/peer" % config.HTTP_PORT, data=body, method="POST",
                                 headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=60) as r:
            out = json.loads(r.read())
    except urllib.error.HTTPError as err:
        out = json.loads(err.read() or b"{}")
    except OSError as err:
        sys.exit("Agent chưa chạy? Bật 'python travel_agent.py run' trước. (%s)" % err)
    print(json.dumps(out, ensure_ascii=False, indent=2))


def cmd_auth():
    import identity_client
    tc = identity_client.TokenClient()
    if not tc.enabled:
        sys.exit("Chưa có client_secret. Đặt file %s (hoặc biến AGENT_CLIENT_SECRET).\n"
                 "Card tạo trước khi Registry tự cấp secret -> theo agent-team-guide (Bước 1), liên hệ đầu mối "
                 "Identity (nhóm 16) để được cấp client_secret cho %s."
                 % (tc.secret_file, config.AGENT_ID))
    try:
        tc.token()
    except identity_client.IdentityError as err:
        sys.exit("Đổi JWT thất bại: %s" % err)
    print(json.dumps(tc.info(), ensure_ascii=False, indent=2))
    print("OK: đã đổi được JWT cho %s (resource %s)." % (config.AGENT_ID, config.BROKER_RESOURCE))


def main():
    args = sys.argv[1:]
    if not args:
        print(__doc__)
        sys.exit(1)
    cmd = args[0]
    if cmd == "run":
        cmd_run("--register" in args, "--replica" in args)
    elif cmd == "ask" and len(args) >= 2:
        cmd_ask(" ".join(args[1:]))
    elif cmd == "chat":
        cmd_chat()
    elif cmd == "send" and len(args) >= 3:
        cmd_send(args[1], " ".join(args[2:]))
    elif cmd == "discover" and len(args) >= 2:
        print(json.dumps(registry_client.discover(args[1]), ensure_ascii=False, indent=2))
    elif cmd == "card":
        print(json.dumps(config.agent_card(), ensure_ascii=False, indent=2))
    elif cmd == "auth":
        cmd_auth()
    elif cmd == "peer" and len(args) >= 3:
        cmd_peer(args[1], " ".join(args[2:]))
    elif cmd == "quota":
        print(json.dumps(gemini_quota.info(), ensure_ascii=False, indent=2))
    elif cmd == "inbox":
        ib = Inbox()
        print(json.dumps({"stats": ib.stats(), "dead_letters": ib.dead_letters()}, ensure_ascii=False, indent=2))
    elif cmd == "status":
        print(registry_client.status_of(config.AGENT_ID))
    else:
        print(__doc__)
        sys.exit(1)


if __name__ == "__main__":
    main()
