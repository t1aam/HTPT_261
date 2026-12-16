"""Inbox bền vững (write-ahead log) cho request nhận từ Broker.

Vấn đề trước đây: agent ACK SAU khi xử lý xong. Một yêu cầu lập lịch trình mất ~15s, còn Broker
giao lại tin chưa ACK sau ~5s -> cùng một tin bị giao lại 3 lần (lọc trùng được nhưng tốn tài nguyên),
và bảng lọc trùng nằm trong RAM nên agent restart là quên hết.

Cách làm mới (giống transactional inbox):
  1. Nhận tin -> GHI XUỐNG ĐĨA (SQLite, INSERT OR IGNORE theo message_id) -> rồi mới ACK ngay.
     Từ đây trách nhiệm xử lý chuyển từ Broker sang agent; tin đã nằm trên đĩa nên không mất.
  2. Worker lấy tin ra xử lý (giới hạn số worker = bulkhead, không để quá tải GPU).
  3. Xong -> đánh dấu done. Gửi response lỗi -> retry với exponential backoff + jitter;
     quá MAX_ATTEMPTS -> chuyển sang dead-letter (state=dead) để người vận hành xem.
  4. Agent chết giữa chừng -> lúc khởi động, tin đang 'processing' được đưa lại hàng đợi (recovery).
     Response có message_id tất định (uuid5 theo request) nên gửi lại cũng không sinh bản thứ hai.
  5. Tin trùng (cùng message_id) -> đã có trên đĩa -> chỉ ACK, không xử lý lại, kể cả sau restart.

Ngữ nghĩa: at-least-once delivery từ Broker + xử lý idempotent = effectively-once.
"""

import json
import os
import random
import sqlite3
import threading
import time

import config

MAX_ATTEMPTS = 5
KEEP_DONE_S = 7 * 86400

_SCHEMA = """
CREATE TABLE IF NOT EXISTS inbox (
    message_id   TEXT PRIMARY KEY,
    state        TEXT NOT NULL,          -- received | processing | retry | done | dead
    envelope     TEXT NOT NULL,
    trace_id     TEXT,
    sender       TEXT,
    received_at  REAL NOT NULL,
    updated_at   REAL NOT NULL,
    attempts     INTEGER NOT NULL DEFAULT 0,
    next_try_at  REAL NOT NULL DEFAULT 0,
    last_error   TEXT
);
CREATE INDEX IF NOT EXISTS inbox_state ON inbox(state, next_try_at);
"""


def backoff_s(attempt, base=1.0, cap=30.0):
    """Exponential backoff + full jitter: ngẫu nhiên trong [0, min(cap, base*2^attempt)].
    Jitter để nhiều bên cùng retry không dồn vào cùng một thời điểm (thundering herd)."""
    return random.uniform(0, min(cap, base * (2 ** attempt)))


class Inbox:
    def __init__(self, path=None):
        self.path = path or os.path.join(config.STATE_DIR, "inbox-%s.sqlite" % config.AGENT_ID)
        self._lock = threading.Lock()
        with self._conn() as c:
            c.executescript(_SCHEMA)

    def _conn(self):
        c = sqlite3.connect(self.path, timeout=10)
        c.execute("PRAGMA journal_mode=WAL")
        c.execute("PRAGMA synchronous=FULL")      # ghi xong mới trả về -> ACK an toàn
        return c

    # ----------------------------------------------------------- ghi nhận
    def accept(self, env, trace_id):
        """Ghi tin xuống đĩa. True nếu là tin mới, False nếu đã có (trùng)."""
        now = time.time()
        with self._lock, self._conn() as c:
            cur = c.execute(
                "INSERT OR IGNORE INTO inbox(message_id, state, envelope, trace_id, sender, received_at,"
                " updated_at) VALUES (?, 'received', ?, ?, ?, ?, ?)",
                (env["message_id"], json.dumps(env, ensure_ascii=False), trace_id, env.get("from"), now, now))
            return cur.rowcount == 1

    def claim(self, message_id):
        """Giành quyền xử lý (received/retry -> processing). Trả (env, trace_id, attempts) hoặc None."""
        with self._lock, self._conn() as c:
            cur = c.execute("UPDATE inbox SET state='processing', updated_at=? "
                            "WHERE message_id=? AND state IN ('received', 'retry')", (time.time(), message_id))
            if cur.rowcount != 1:
                return None
            row = c.execute("SELECT envelope, trace_id, attempts FROM inbox WHERE message_id=?",
                            (message_id,)).fetchone()
        return json.loads(row[0]), row[1], row[2]

    def done(self, message_id):
        with self._lock, self._conn() as c:
            c.execute("UPDATE inbox SET state='done', updated_at=? WHERE message_id=?",
                      (time.time(), message_id))

    def fail(self, message_id, error):
        """Lỗi khi xử lý/gửi response -> hẹn thử lại (backoff) hoặc dead-letter. Trả state mới."""
        with self._lock, self._conn() as c:
            attempts = c.execute("SELECT attempts FROM inbox WHERE message_id=?",
                                 (message_id,)).fetchone()[0] + 1
            state = "dead" if attempts >= MAX_ATTEMPTS else "retry"
            c.execute("UPDATE inbox SET state=?, attempts=?, next_try_at=?, last_error=?, updated_at=? "
                      "WHERE message_id=?",
                      (state, attempts, time.time() + backoff_s(attempts), str(error)[:300], time.time(),
                       message_id))
        return state, attempts

    # ----------------------------------------------------------- phục hồi / bảo trì
    def recover(self):
        """Gọi lúc khởi động: tin đang 'processing' là do lần chạy trước chết giữa chừng -> xử lý lại."""
        with self._lock, self._conn() as c:
            c.execute("UPDATE inbox SET state='received' WHERE state='processing'")
            c.execute("DELETE FROM inbox WHERE state='done' AND updated_at < ?", (time.time() - KEEP_DONE_S,))
            return [(r[0], r[1]) for r in c.execute("SELECT message_id, trace_id FROM inbox "
                                                    "WHERE state='received' ORDER BY received_at")]

    def due(self):
        """Các tin đến hạn thử lại."""
        with self._lock, self._conn() as c:
            return [r[0] for r in c.execute("SELECT message_id FROM inbox WHERE state='retry' AND next_try_at<=?",
                                            (time.time(),))]

    def stats(self):
        with self._lock, self._conn() as c:
            return dict(c.execute("SELECT state, COUNT(*) FROM inbox GROUP BY state").fetchall())

    def dead_letters(self, limit=20):
        with self._lock, self._conn() as c:
            return [{"message_id": r[0], "from": r[1], "attempts": r[2], "last_error": r[3]}
                    for r in c.execute("SELECT message_id, sender, attempts, last_error FROM inbox "
                                       "WHERE state='dead' ORDER BY updated_at DESC LIMIT ?", (limit,))]
