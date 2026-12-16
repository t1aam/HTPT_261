"""Client cho Identity (Team 3) - đổi client_secret lấy JWT để gọi Broker.

Theo "Hướng dẫn tích hợp Auth cho Các nhóm Agent" (2026-12-01):
  POST https://identity.truongson.dev/oauth/token
    Basic auth: username = agent_id, password = client_secret
    form: grant_type=client_credentials, resource=urn:mi4304:staging:broker,
          scope="broker:send broker:receive broker:ack"
  -> {"access_token", "token_type": "Bearer", "expires_in": 300, "scope"}

Quy tắc:
  * Giữ token trong RAM, KHÔNG xin trước mỗi request.
  * Xin lại khi: khởi động / còn < 30s là hết hạn / Broker trả 401 bất thường (xin lại 1 lần).
  * KHÔNG bao giờ in client_secret, access_token hay header Authorization ra log.
Chỉ dùng thư viện chuẩn.
"""

import base64
import json
import os
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

import config
from obs import log_event

REFRESH_BEFORE_S = 30


class IdentityError(RuntimeError):
    pass


class TokenClient:
    def __init__(self, agent_id=None, secret_file=None, identity_url=None,
                 resource=None, scopes=None):
        self.agent_id = agent_id or config.AGENT_ID
        self.secret_file = secret_file or config.IDENTITY_SECRET_FILE
        self.url = (identity_url or config.IDENTITY_URL).rstrip("/")
        self.resource = resource or config.BROKER_RESOURCE
        self.scopes = scopes or config.BROKER_SCOPES
        self._secret = None
        self._token = None
        self._expires_at = 0.0
        self._lock = threading.Lock()
        self._load_secret()

    # ------------------------------------------------------------------ secret
    def _load_secret(self):
        secret = None
        if self.agent_id == config.AGENT_ID:                # biến môi trường chỉ áp cho ID chính
            secret = os.environ.get("AGENT_CLIENT_SECRET")
        if not secret and self.secret_file and os.path.exists(self.secret_file):
            with open(self.secret_file, encoding="utf-8-sig") as f:
                secret = f.read().strip()
        self._secret = secret or None

    @property
    def enabled(self):
        return bool(self._secret)

    # ------------------------------------------------------------------ token
    def _fetch(self):
        basic = "%s:%s" % (urllib.parse.quote_plus(self.agent_id), urllib.parse.quote_plus(self._secret))
        body = urllib.parse.urlencode({
            "grant_type": "client_credentials",
            "resource": self.resource,
            "scope": " ".join(self.scopes),
        }).encode("ascii")
        req = urllib.request.Request(self.url + "/oauth/token", data=body, method="POST", headers={
            "Content-Type": "application/x-www-form-urlencoded",
            "Authorization": "Basic " + base64.b64encode(basic.encode("utf-8")).decode("ascii"),
        })
        t0 = time.time()
        try:
            with urllib.request.urlopen(req, timeout=10) as resp:
                data = json.loads(resp.read())
        except urllib.error.HTTPError as err:
            try:
                code = json.loads(err.read() or b"{}").get("error")
            except ValueError:
                code = None
            log_event("identity.token.error", http=err.code, error=code)
            raise IdentityError("Identity HTTP %s %s" % (err.code, code or ""))
        except OSError as err:
            log_event("identity.token.error", error=str(err))
            raise IdentityError("Không kết nối được Identity: %s" % err)
        token = data.get("access_token")
        if not token:
            raise IdentityError("Identity không trả access_token")
        expires_in = int(data.get("expires_in") or 300)
        self._token = token
        self._expires_at = time.time() + expires_in
        # Chỉ log metadata, không log token.
        log_event("identity.token", expires_in=expires_in, scope=data.get("scope"),
                  latency_ms=int((time.time() - t0) * 1000))

    def token(self, force=False):
        if not self.enabled:
            return None
        with self._lock:
            if force or not self._token or time.time() > self._expires_at - REFRESH_BEFORE_S:
                self._fetch()
            return self._token

    def auth_headers(self, force=False):
        tok = self.token(force)
        return {"Authorization": "Bearer " + tok} if tok else {}

    def info(self):
        """Thông tin an toàn để hiển thị (không chứa bí mật)."""
        return {"enabled": self.enabled, "secret_file": self.secret_file,
                "token_cached": bool(self._token),
                "expires_in_s": max(0, int(self._expires_at - time.time())) if self._token else None}
