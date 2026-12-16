"""Client cho Agent Registry (Team 1).

  * discover(capability)      : tìm Provider ONLINE theo capability (không cần token)
  * Lifecycle (tùy chọn)      : register / re-register / heartbeat 10s / unregister
    -> dùng khi KHÔNG chạy Companion của Team 1. Mỗi Agent ID chỉ được có MỘT lifecycle
       manager: hoặc Companion, hoặc cái này, không chạy cả hai.
"""

import json
import os
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

import config
from obs import log_event


def _call(method, path, body=None, headers=None, timeout=8):
    url = config.REGISTRY_URL + path
    data = json.dumps(body).encode("utf-8") if body is not None else None
    req = urllib.request.Request(url, data=data, method=method)
    req.add_header("Content-Type", "application/json")
    for k, v in (headers or {}).items():
        req.add_header(k, v)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read()
            return resp.status, (json.loads(raw) if raw else {})
    except urllib.error.HTTPError as err:
        raw = err.read()
        try:
            return err.code, json.loads(raw) if raw else {}
        except ValueError:
            return err.code, {"raw": raw.decode("utf-8", "replace")}


def _write_secret(path, value):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        f.write(value)
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass


# ------------------------------------------------------------------ discovery
def discover(capability, domain=None):
    q = {"capability": capability}
    if domain:
        q["domain"] = domain
    t0 = time.time()
    status, body = _call("GET", "/v1/agents?" + urllib.parse.urlencode(q))
    if status != 200:
        raise RuntimeError("Registry discovery HTTP %s" % status)
    providers = [p for p in body if p.get("agent_id") != config.AGENT_ID]
    log_event("registry.discover", capability=capability, found=len(providers),
              latency_ms=int((time.time() - t0) * 1000))
    return providers


_any_cache = {}           # (caps, domain) -> (ts, providers)
DISCOVER_CACHE_S = 30


def discover_any(capabilities, domain=None):
    """Tìm provider theo NHIỀU tên capability rồi theo domain (các nhóm đặt tên capability khác nhau,
    vd. weather_forecast / forecast / get_weather). Gộp, bỏ trùng, giữ thứ tự ưu tiên; cache 30s
    để không dội Registry. Registry lỗi hẳn -> ném lỗi để bên gọi dùng nguồn dự phòng."""
    key = (tuple(capabilities), domain)
    hit = _any_cache.get(key)
    if hit and time.time() - hit[0] < DISCOVER_CACHE_S:
        return hit[1]
    found, seen, errors = [], set(), 0
    queries = [{"capability": c} for c in capabilities] + ([{"domain": domain}] if domain else [])
    for q in queries:
        try:
            status, body = _call("GET", "/v1/agents?" + urllib.parse.urlencode(q))
        except Exception:
            status, body = None, None
        if status != 200 or not isinstance(body, list):
            errors += 1
            continue
        for p in body:
            aid = p.get("agent_id")
            if aid and aid != config.AGENT_ID and aid not in seen:
                seen.add(aid)
                found.append(p)
    if errors == len(queries):
        raise RuntimeError("Registry discovery lỗi ở mọi truy vấn")
    log_event("registry.discover", capabilities=",".join(capabilities), domain=domain, found=len(found),
              providers=",".join(p["agent_id"] for p in found) or None)
    _any_cache[key] = (time.time(), found)
    return found


def status_of(agent_id):
    return _call("GET", "/v1/agents/%s/status" % urllib.parse.quote(agent_id))


def get_card(agent_id):
    """Agent Card hiện tại trên Registry (dict) hoặc None nếu không hỏi được."""
    try:
        code, body = _call("GET", "/v1/agents/%s" % urllib.parse.quote(agent_id))
    except Exception:
        return None
    return body if code == 200 and isinstance(body, dict) else None


def current_status(agent_id):
    """'ONLINE' / 'UNREACHABLE' / 'OFFLINE' / 'NOT_FOUND', hoặc None nếu KHÔNG hỏi được Registry
    (mất mạng): None nghĩa là 'không biết', không được coi là leader đã chết."""
    try:
        code, body = status_of(agent_id)
    except Exception:
        return None
    if code == 404:
        return "NOT_FOUND"
    if code != 200 or not isinstance(body, dict):
        return None
    return body.get("status")


# ------------------------------------------------------------------ lifecycle
class Lifecycle:
    def __init__(self, card=None, credential_file=None, join_token=None):
        self.card = card or config.agent_card()
        self.cred_file = credential_file or config.REGISTRY_CREDENTIAL_FILE
        self.join_token = join_token or config.REGISTRY_JOIN_TOKEN
        self.credential = None
        self.state = "INIT"
        self._stop = threading.Event()
        self.on_lease_lost = None                 # replica mode: gọi khi bản khác đã giữ ID -> tự lùi
        if os.path.exists(self.cred_file):
            with open(self.cred_file, encoding="utf-8") as f:
                self.credential = f.read().strip()

    def register(self):
        if self.credential:                       # re-register bằng credential cũ
            status, body = _call("POST", "/v1/agents", self.card,
                                 {"Authorization": "Bearer " + self.credential})
        elif self.join_token:                     # tạo ID mới bằng join token
            status, body = _call("POST", "/v1/agents", self.card,
                                 {"X-Registry-Join-Token": self.join_token})
            if status == 201 and body.get("credential"):
                self.credential = body["credential"]
                _write_secret(self.cred_file, self.credential)
                log_event("registry.credential.saved", path=self.cred_file)
            # Registry cấp Identity client_secret MỘT LẦN khi tạo ID mới -> lưu ngay.
            if status == 201 and body.get("identity_client_secret"):
                _write_secret(config.IDENTITY_SECRET_FILE, body["identity_client_secret"])
                log_event("registry.identity_secret.saved", path=config.IDENTITY_SECRET_FILE)
        else:
            raise RuntimeError("Chưa có credential (%s) và chưa đặt REGISTRY_JOIN_TOKEN" % self.cred_file)
        if status not in (200, 201):
            raise RuntimeError("Register HTTP %s: %s" % (status, body))
        self.state = "ONLINE"
        log_event("registry.register", http=status, agent_id=self.card["agent_id"])

    def heartbeat_loop(self, stop):
        while not stop.wait(config.HEARTBEAT_INTERVAL):
            try:
                status, body = _call("POST", "/v1/agents/%s/heartbeat" % self.card["agent_id"],
                                     headers={"Authorization": "Bearer " + self.credential})
                if status in (404, 409):          # lease hết hạn -> phải re-register
                    log_event("registry.heartbeat.expired", http=status)
                    if self.on_lease_lost and current_status(self.card["agent_id"]) == "ONLINE":
                        # Lease của mình đã hết NHƯNG ID đang ONLINE -> một bản sao khác đã lên làm
                        # leader. Không giành lại (tránh split-brain) -> lùi xuống standby.
                        stop.set()
                        self.on_lease_lost()
                        return
                    self.register()
                elif status != 200:
                    log_event("registry.heartbeat.error", http=status)
            except Exception as err:              # Registry tạm mất -> thử lại chu kỳ sau
                log_event("registry.heartbeat.error", error=str(err))

    def start(self):
        self.register()
        self._stop = threading.Event()            # mỗi lần lên leader một luồng heartbeat mới
        threading.Thread(target=self.heartbeat_loop, args=(self._stop,), daemon=True).start()

    def pause(self):
        """Ngừng heartbeat nhưng KHÔNG unregister (dùng khi lùi xuống standby)."""
        self._stop.set()
        self.state = "STANDBY"

    def stop(self):
        self._stop.set()
        if self.credential:
            try:
                _call("POST", "/v1/agents/%s/unregister" % self.card["agent_id"],
                      headers={"Authorization": "Bearer " + self.credential}, timeout=4)
                log_event("registry.unregister")
            except Exception:
                pass
