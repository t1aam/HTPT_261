"""Client cho Message Broker (Team 2) - chỉ dùng thư viện chuẩn.

Dựa trên agent mẫu của Team 2, bổ sung:
  * request(): gửi tin rồi CHỜ response tương ứng (khớp reply_to) có timeout
    -> dùng để delegate việc cho agent khác.
  * send() tự retry khi lỗi mạng / 5xx với CÙNG message_id (broker coi là duplicate,
    không tạo bản thứ hai) -> gửi an toàn kiểu at-least-once + idempotent.
  * message_id của response được sinh tất định từ message_id của request
    -> nếu agent khởi động lại và xử lý lại cùng một request, broker nhận ra trùng.
  * Auth (Team 3): kẹp "Authorization: Bearer <JWT>" vào /send, /receive, /ack.
    JWT lấy từ Identity (identity_client.TokenClient), cache trong RAM, tự xin lại trước
    khi hết hạn 30s; gặp 401 thì xin lại token 1 lần rồi thử lại.
  * Inbox bền vững (inbox.py): request được ghi xuống đĩa rồi mới ACK, xử lý bằng pool worker
    giới hạn (bulkhead), lỗi thì retry backoff + jitter, quá số lần -> dead-letter.
  * Retry khi gửi dùng exponential backoff + jitter.
  * Lamport clock: mọi payload gửi đi mang "lamport"; nhận tin thì observe() để giữ thứ tự nhân quả.
  * request() gắn "deadline" (ISO UTC) vào payload: agent nhận biết bên gọi chờ đến khi nào.
"""

import json
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
import urllib.error
import urllib.parse
import urllib.request
import uuid

import config
import lamport
from identity_client import IdentityError, TokenClient
from inbox import backoff_s
from obs import log_event, now_iso

POLL_WAIT = 20
WORKERS = config.INBOX_WORKERS


def deadline_iso(seconds_from_now):
    t = datetime.now(timezone.utc) + timedelta(seconds=seconds_from_now)
    return t.isoformat(timespec="milliseconds").replace("+00:00", "Z")


def parse_deadline(value):
    """deadline trong payload -> epoch giây. Nhận ISO-8601 hoặc số (epoch giây/ms). Sai -> None."""
    if value is None or value == "":
        return None
    try:
        if isinstance(value, (int, float)):
            return value / 1000.0 if value > 1e11 else float(value)
        return datetime.fromisoformat(str(value).replace("Z", "+00:00")).timestamp()
    except (TypeError, ValueError):
        return None
_NS = uuid.UUID("6f1c2e7a-0b9d-4a51-9a3e-2f7c1d8e4b10")


def _post_json(url, body, trace_id=None, timeout=8, headers=None):
    req = urllib.request.Request(url, data=json.dumps(body, ensure_ascii=False).encode("utf-8"),
                                 method="POST", headers={"Content-Type": "application/json"})
    if trace_id:
        req.add_header("X-Trace-Id", trace_id)
    for k, v in (headers or {}).items():
        req.add_header(k, v)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.status, json.loads(resp.read() or b"{}")
    except urllib.error.HTTPError as err:
        try:
            return err.code, json.loads(err.read() or b"{}")
        except ValueError:
            return err.code, {}


class Broker:
    def __init__(self, agent_id=None, broker_url=None):
        self.agent_id = agent_id or config.AGENT_ID
        self.url = broker_url or config.BROKER_URL
        self.handler = None                 # hàm handler(envelope, trace_id) cho tin mới
        self._states = {}                   # message_id -> "processing" | "done"
        self._lock = threading.Lock()
        self._waiters = {}                  # message_id đã gửi -> {"event", "reply"}
        self.connected = False
        self.last_poll_error = None
        self.auth = None
        self.inbox = None                   # Inbox() -> bật chế độ ghi đĩa rồi ACK (agent chính)
        self._paused = threading.Event()    # replica STANDBY: ngừng kéo tin (bản leader kéo)
        self._pool = None
        if config.BROKER_AUTH != "off":
            if self.agent_id == config.AGENT_ID:
                self.auth = TokenClient(self.agent_id)
            else:                           # agent_id phụ (vd. *_client) dùng file secret riêng
                self.auth = TokenClient(self.agent_id, secret_file=config.IDENTITY_SECRET_FILE.replace(
                    config.AGENT_ID, self.agent_id))
            if not self.auth.enabled:
                if config.BROKER_AUTH == "required":
                    raise IdentityError("BROKER_AUTH=required nhưng chưa có client_secret (%s)"
                                        % self.auth.secret_file)
                self.auth = None
        log_event("broker.auth", agent=self.agent_id,
                  mode="jwt" if self.auth else "none", broker=self.url)

    def _headers(self, force=False):
        return self.auth.auth_headers(force) if self.auth else {}

    def _post_auth(self, url, body, trace_id=None, timeout=8):
        """POST kèm JWT; gặp 401 thì xin token mới 1 lần rồi gửi lại."""
        status, resp = _post_json(url, body, trace_id, timeout, self._headers())
        if status == 401 and self.auth:
            log_event("broker.auth.401", url=url.rsplit("/", 1)[-1], trace_id=trace_id)
            status, resp = _post_json(url, body, trace_id, timeout, self._headers(force=True))
        return status, resp

    # ------------------------------------------------------------------ gửi
    def send(self, to, payload, msg_type="request", reply_to=None, conversation_id=None,
             trace_id=None, message_id=None, retries=3):
        message_id = message_id or str(uuid.uuid4())
        clock = None
        if isinstance(payload, dict):
            clock = lamport.tick(self.agent_id)
            payload = dict(payload, lamport=clock)
        envelope = {
            "message_id": message_id,
            "timestamp": now_iso(),
            "from": self.agent_id,
            "to": to,
            "type": msg_type,
            "payload": payload,
        }
        if reply_to:
            envelope["reply_to"] = reply_to
        if conversation_id:
            envelope["conversation_id"] = conversation_id
        trace_id = trace_id or uuid.uuid4().hex          # dạng hex như agent-team-guide
        last_err = None
        for attempt in range(1, retries + 1):
            t0 = time.time()
            try:
                status, body = self._post_auth(self.url + "/send", envelope, trace_id)
            except (OSError, IdentityError) as err:   # mất mạng, timeout, Identity tạm lỗi
                status, body, last_err = None, {}, err
            latency = int((time.time() - t0) * 1000)
            if status == 202:
                log_event("broker.send", to=to, type=msg_type, message_id=message_id,
                          trace_id=trace_id, attempt=attempt, latency_ms=latency,
                          duplicate=body.get("duplicate"), lamport=clock)
                return message_id, body
            if status == 409 and msg_type != "request":
                # Response cùng id đã gửi trước đó (agent restart) -> coi như đã gửi.
                log_event("broker.send.dup", to=to, message_id=message_id, trace_id=trace_id)
                return message_id, body
            if status is not None and status < 500:
                raise RuntimeError("/send HTTP %s: %s" % (status, body.get("message", body)))
            last_err = last_err or "HTTP %s" % status
            wait = backoff_s(attempt, base=0.5, cap=8)
            log_event("broker.send.retry", to=to, message_id=message_id, attempt=attempt,
                      error=str(last_err), backoff_s=round(wait, 2))
            if attempt < retries:
                time.sleep(wait)
        raise RuntimeError("Gửi tới %s thất bại sau %d lần: %s" % (to, retries, last_err))

    def reply(self, request_env, payload, trace_id=None, msg_type="response"):
        """Trả lời một request: to=from gốc, reply_to=id gốc, giữ conversation_id + trace."""
        rid = str(uuid.uuid5(_NS, "%s|%s" % (self.agent_id, request_env["message_id"])))
        return self.send(request_env["from"], payload, msg_type=msg_type,
                         reply_to=request_env["message_id"],
                         conversation_id=request_env.get("conversation_id"),
                         trace_id=trace_id, message_id=rid)

    def request(self, to, payload, timeout=None, conversation_id=None, trace_id=None):
        """Gửi request và chờ response. Trả envelope response, hoặc ném TimeoutError."""
        timeout = timeout or config.DELEGATE_TIMEOUT
        if isinstance(payload, dict) and "deadline" not in payload:
            payload = dict(payload, deadline=deadline_iso(timeout))   # bên nhận biết mình chờ tới khi nào
        message_id = str(uuid.uuid4())
        waiter = {"event": threading.Event(), "reply": None}
        with self._lock:
            self._waiters[message_id] = waiter
        t0 = time.time()
        try:
            self.send(to, payload, "request", conversation_id=conversation_id,
                      trace_id=trace_id, message_id=message_id)
            if not waiter["event"].wait(timeout):
                log_event("delegate.timeout", to=to, message_id=message_id, trace_id=trace_id,
                          timeout_s=round(timeout, 1))
                raise TimeoutError("%s không trả lời trong %.0fs" % (to, timeout))
            log_event("delegate.ok", to=to, message_id=message_id, trace_id=trace_id,
                      latency_ms=int((time.time() - t0) * 1000))
            return waiter["reply"]
        finally:
            with self._lock:
                self._waiters.pop(message_id, None)

    # ------------------------------------------------------------------ nhận
    def ack(self, message_id, outcome, trace_id=None):
        url = "%s/messages/%s/ack" % (self.url, urllib.parse.quote(message_id, safe=""))
        try:
            status, body = self._post_auth(url, {"agent_id": self.agent_id, "status": outcome}, trace_id)
        except (OSError, IdentityError) as err:
            status, body = None, {"error": str(err)}
        if status != 200:
            log_event("broker.ack.error", message_id=message_id, http=status)
        else:
            log_event("broker.ack", message_id=message_id, outcome=outcome, trace_id=trace_id)

    def _process(self, env, trace_id):
        mid = env["message_id"]
        try:
            if self.handler:
                self.handler(env, trace_id)
        except Exception as err:            # để broker gửi lại sau 5 giây
            log_event("handle.error", message_id=mid, error=repr(err), trace_id=trace_id)
            with self._lock:
                self._states.pop(mid, None)
            self.ack(mid, "failed", trace_id)
            return
        with self._lock:
            self._states[mid] = "done"
        self.ack(mid, "success", trace_id)

    def on_message(self, env, trace_id):
        mid = env.get("message_id")
        if not mid:
            return
        payload = env.get("payload")
        if isinstance(payload, dict) and "lamport" in payload:
            env["_lamport_local"] = lamport.observe(payload["lamport"], self.agent_id)
        # 1) Response cho một request() đang chờ -> đánh thức luồng đang chờ.
        reply_to = env.get("reply_to")
        if env.get("type") in ("response", "final") and reply_to:
            with self._lock:
                waiter = self._waiters.get(reply_to)
            if waiter is not None:
                # ACK đồng bộ TRƯỚC khi đánh thức người chờ: nếu ACK ở luồng daemon mà process
                # thoát ngay (lệnh send), ACK bị mất -> broker giao lại response cũ.
                self.ack(mid, "success", trace_id)
                waiter["reply"] = env
                waiter["event"].set()
                return
        # 2a) Agent chính: request -> ghi đĩa -> ACK ngay -> worker xử lý (xem inbox.py).
        if self.inbox is not None and env.get("type") == "request":
            try:
                is_new = self.inbox.accept(env, trace_id)
            except Exception as err:            # đĩa lỗi -> KHÔNG ACK, để Broker giao lại sau
                log_event("inbox.error", message_id=mid, error=repr(err), trace_id=trace_id)
                return
            self.ack(mid, "success", trace_id)
            log_event("broker.recv", type="request", frm=env.get("from"), message_id=mid, trace_id=trace_id,
                      duplicate=None if is_new else True, lamport=env.get("_lamport_local"),
                      durable=True)
            if is_new:
                self._submit(mid)
            return
        # 2b) Chế độ cũ (client test): lọc trùng trong RAM rồi xử lý ở luồng riêng.
        with self._lock:
            state = self._states.get(mid)
            if state is None:
                self._states[mid] = "processing"
                if len(self._states) > 5000:           # giới hạn bộ nhớ
                    for k in list(self._states)[:1000]:
                        if self._states[k] == "done":
                            del self._states[k]
        log_event("broker.recv", type=env.get("type"), frm=env.get("from"), message_id=mid,
                  trace_id=trace_id, duplicate=state is not None or None)
        if state is None:
            threading.Thread(target=self._process, args=(env, trace_id), daemon=True).start()
        elif state == "done":
            threading.Thread(target=self.ack, args=(mid, "success", trace_id), daemon=True).start()
        # state == "processing": luồng kia sẽ ACK

    # ------------------------------------------------------------------ inbox workers
    def _submit(self, mid):
        self._pool.submit(self._run_inbox, mid)

    def _run_inbox(self, mid):
        claimed = self.inbox.claim(mid)
        if not claimed:                          # worker khác đang/đã xử lý
            return
        env, trace_id, attempts = claimed
        t0 = time.time()
        try:
            self.handler(env, trace_id)
        except Exception as err:
            state, n = self.inbox.fail(mid, err)
            log_event("inbox.dead_letter" if state == "dead" else "inbox.retry", message_id=mid,
                      attempt=n, error=repr(err)[:200], trace_id=trace_id)
            return
        self.inbox.done(mid)
        log_event("inbox.done", message_id=mid, attempt=attempts + 1, trace_id=trace_id,
                  latency_ms=int((time.time() - t0) * 1000))

    def _retry_loop(self, stop_event=None):
        while not (stop_event and stop_event.is_set()):
            time.sleep(2)
            try:
                for mid in self.inbox.due():
                    self._submit(mid)
            except Exception as err:
                log_event("inbox.error", error=repr(err))

    def start_inbox(self, inbox):
        """Bật inbox bền vững + xử lý lại tin còn dở từ lần chạy trước (crash recovery)."""
        self.inbox = inbox
        self._pool = ThreadPoolExecutor(max_workers=WORKERS, thread_name_prefix="inbox")
        pending = inbox.recover()
        for mid, trace_id in pending:            # tin đã ACK nhưng lần chạy trước chưa xử lý xong
            log_event("inbox.recover", message_id=mid, pending=len(pending), trace_id=trace_id)
            self._submit(mid)
        threading.Thread(target=self._retry_loop, daemon=True).start()

    def poll_forever(self, stop_event=None):
        log_event("broker.poll.start", broker=self.url)
        wait = 0                     # lần đầu không chờ -> biết ngay đã kết nối (health 200 sớm)
        force_token = False
        while not (stop_event and stop_event.is_set()):
            if self._paused.is_set():
                self.connected = False
                time.sleep(0.5)
                wait = 0
                continue
            q = urllib.parse.urlencode({"agent_id": self.agent_id, "wait": wait, "limit": 10})
            try:
                req = urllib.request.Request("%s/receive?%s" % (self.url, q),
                                             headers=self._headers(force_token))
                force_token = False
                with urllib.request.urlopen(req, timeout=wait + 10) as resp:
                    messages = json.loads(resp.read() or b"[]")
                self.connected = True
                self.last_poll_error = None
                wait = POLL_WAIT
            except urllib.error.HTTPError as err:
                self.connected = False
                self.last_poll_error = "HTTP %s" % err.code
                if err.code == 401 and self.auth:
                    force_token = True                 # token hết hạn/bị từ chối -> xin lại
                log_event("broker.poll.error", http=err.code,
                          hint={401: "token thiếu/hết hạn/sai resource",
                                403: "token thiếu scope hoặc agent_id != sub"}.get(err.code),
                          retry_in_s=3)
                time.sleep(3)
                continue
            except Exception as err:
                self.connected = False
                self.last_poll_error = str(err)
                log_event("broker.poll.error", error=str(err), retry_in_s=3)
                time.sleep(3)
                continue
            for env in messages:
                self.on_message(env, env.pop("trace_id", None))

    def pause(self):
        self._paused.set()
        log_event("broker.poll.pause")

    def resume(self):
        if self._paused.is_set():
            self._paused.clear()
            log_event("broker.poll.resume")

    def start(self, paused=False):
        if paused:
            self._paused.set()
        t = threading.Thread(target=self.poll_forever, daemon=True)
        t.start()
        return t
