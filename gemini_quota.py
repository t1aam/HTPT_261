# -*- coding: utf-8 -*-
"""Quản lý quota Gemini: đếm lượt/token, chừa phần cho việc quan trọng, hết thì nhường Qwen local.

Google giới hạn theo project và theo model: số lượt/phút, token/phút, số lượt/ngày (reset 0h giờ Thái Bình Dương).
Thứ tự ưu tiên khi quota cạn dần (VIẾT câu trả lời quan trọng hơn vì Qwen viết kém Gemini nhiều nhất):
  nlu   (đọc hiểu) nhường Qwen trước : dùng tới 70% lượt ngày, 60% lượt phút
  retry (viết lại)                   : tới 85% lượt ngày, 85% lượt phút
  write (viết)                       : tới 100%
Google vẫn trả 429 -> nghỉ đúng thời gian Google báo (hết lượt ngày: tới giờ reset) và tự quay lại Gemini sau đó.
Dữ liệu nằm ở SQLite dùng chung cho mọi tiến trình trên máy (2 replica chung một key). SQLite lỗi thì bỏ qua việc
đếm, không làm hỏng câu trả lời."""

import datetime
import hashlib
import json
import re
import sqlite3
import time

import config
from obs import log_event

SHARE = {"nlu": (0.70, 0.60), "retry": (0.85, 0.85), "write": (1.0, 1.0)}      # (phần lượt ngày, phần lượt phút)


class QuotaExceeded(RuntimeError):
    pass


def _db():
    con = sqlite3.connect(config.GEMINI_QUOTA_DB, timeout=2, isolation_level=None)
    con.execute("PRAGMA journal_mode=WAL")
    con.execute("CREATE TABLE IF NOT EXISTS calls(id INTEGER PRIMARY KEY, ts REAL, model TEXT, kind TEXT, tokens INTEGER)")
    con.execute("CREATE INDEX IF NOT EXISTS i_calls ON calls(model, ts)")
    con.execute("CREATE TABLE IF NOT EXISTS state(k TEXT PRIMARY KEY, v TEXT)")
    con.execute("CREATE TABLE IF NOT EXISTS cache(k TEXT PRIMARY KEY, ts REAL, v TEXT)")
    return con


def _pt_offset(t):
    """Giờ Thái Bình Dương so với UTC (giây). Không có dữ liệu múi giờ thì dùng UTC-8."""
    try:
        from zoneinfo import ZoneInfo
        return datetime.datetime.fromtimestamp(t, ZoneInfo("America/Los_Angeles")).utcoffset().total_seconds()
    except Exception:
        return -8 * 3600


def day_start(t=None):
    t = t or time.time()
    off = _pt_offset(t)
    return (t + off) // 86400 * 86400 - off


def _state(con, key, default=None):
    row = con.execute("SELECT v FROM state WHERE k=?", (key,)).fetchone()
    return json.loads(row[0]) if row else default


def _limits(con, model):
    """Giới hạn cấu hình; Google từng báo số thật trong lỗi 429 thì lấy số đó."""
    return (_state(con, "rpd:" + model) or config.GEMINI_RPD, _state(con, "rpm:" + model) or config.GEMINI_RPM)


def _why_not(con, model, kind, now):
    until, why = _state(con, "blocked:" + model, (0, ""))
    if now < until:
        return "Google báo hết quota (%s), thử lại sau %d s" % (why, until - now)
    rpd, rpm = _limits(con, model)
    day_share, min_share = SHARE.get(kind, SHARE["write"])
    count = lambda since: con.execute("SELECT COUNT(*) FROM calls WHERE model=? AND ts>=?", (model, since)).fetchone()[0]
    if rpd and count(day_start(now)) >= rpd * day_share:
        return "đã dùng %d%% lượt ngày" % (day_share * 100)
    if rpm and count(now - 60) >= max(1, int(rpm * min_share)):
        return "đã dùng %d%% lượt phút" % (min_share * 100)
    return None


def why_not(model, kind="write"):
    """None nếu còn quota cho việc này, không thì lý do (chỉ xem, không trừ lượt)."""
    try:
        con = _db()
        try:
            return _why_not(con, model, kind, time.time())
        finally:
            con.close()
    except sqlite3.Error:
        return None


def take(model, kind="write"):
    """Trừ một lượt ngay trước khi gọi (kiểm tra và trừ trong một giao dịch). Trả id để ghi token sau."""
    try:
        con = _db()
        try:
            con.execute("BEGIN IMMEDIATE")
            now = time.time()
            why = _why_not(con, model, kind, now)
            cid = None if why else con.execute("INSERT INTO calls(ts,model,kind,tokens) VALUES(?,?,?,0)",
                                               (now, model, kind)).lastrowid
            con.execute("DELETE FROM calls WHERE ts<?", (now - 3 * 86400,))
            con.execute("COMMIT")
        finally:
            con.close()
    except sqlite3.Error as err:
        log_event("gemini.quota.error", error=str(err)[:100])
        return None
    if why:
        raise QuotaExceeded(why)
    return cid


def done(cid, tokens):
    if not cid:
        return
    try:
        con = _db()
        try:
            con.execute("UPDATE calls SET tokens=? WHERE id=?", (int(tokens or 0), cid))
        finally:
            con.close()
    except sqlite3.Error:
        pass


def on_429(model, body):
    """Đọc lỗi 429: hết lượt ngày -> nghỉ tới giờ reset; hết lượt/token phút -> nghỉ theo retryDelay."""
    now, wait, daily, limits = time.time(), 60.0, False, {}
    try:
        details = json.loads(body).get("error", {}).get("details") or []
    except (ValueError, AttributeError):
        details = []
    for d in details:
        m = re.match(r"([\d.]+)s$", str(d.get("retryDelay", "")))
        if m:
            wait = max(1.0, float(m.group(1)) + 1)
        for v in d.get("violations") or []:
            qid, value = str(v.get("quotaId", "")), str(v.get("quotaValue", ""))
            if "PerDay" in qid:
                daily = True
            if "Request" in qid and value.isdigit() and int(value):
                limits["rpd:" if "PerDay" in qid else "rpm:"] = int(value)
    until = day_start(now) + 86400 + 60 if daily else now + min(wait, 3600)
    why = "hết lượt trong ngày" if daily else "quá nhanh trong phút"
    try:
        con = _db()
        try:
            for k, v in [("blocked:" + model, (until, why))] + [(k + model, v) for k, v in limits.items()]:
                con.execute("INSERT OR REPLACE INTO state VALUES(?,?)", (k, json.dumps(v)))
        finally:
            con.close()
    except sqlite3.Error:
        pass
    log_event("gemini.quota.blocked", model=model, reason=why, wait_s=int(until - now), **({"limit": limits} if limits else {}))


# ------------------------------------------------------------------ bộ nhớ đệm: câu hỏi y hệt thì không tốn lượt
def cache_key(*parts):
    return hashlib.sha256("\x1f".join(parts).encode("utf-8")).hexdigest()


def cache_get(key, max_age_s):
    try:
        con = _db()
        try:
            row = con.execute("SELECT v FROM cache WHERE k=? AND ts>=?", (key, time.time() - max_age_s)).fetchone()
        finally:
            con.close()
        return row[0] if row else None
    except sqlite3.Error:
        return None


def cache_put(key, value):
    try:
        con = _db()
        try:
            con.execute("INSERT OR REPLACE INTO cache VALUES(?,?,?)", (key, time.time(), value))
            con.execute("DELETE FROM cache WHERE ts<?", (time.time() - 7 * 86400,))
        finally:
            con.close()
    except sqlite3.Error:
        pass


def info(model=None):
    model = model or config.ANSWER_MODEL
    try:
        con = _db()
        try:
            now, d0 = time.time(), day_start()
            rpd, rpm = _limits(con, model)
            rows = con.execute("SELECT kind,COUNT(*),SUM(tokens) FROM calls WHERE model=? AND ts>=? GROUP BY kind",
                               (model, d0)).fetchall()
            minute = con.execute("SELECT COUNT(*) FROM calls WHERE model=? AND ts>=?", (model, now - 60)).fetchone()[0]
            learned = bool(_state(con, "rpd:" + model))
            who = {k: _why_not(con, model, k, now) for k in ("nlu", "write")}
        finally:
            con.close()
    except sqlite3.Error as err:
        return {"error": str(err)[:100]}
    return {"model": model, "used_today": sum(r[1] for r in rows), "limit_day": rpd or None,
            "limit_day_source": "Google báo" if learned else "GEMINI_RPD (tự đặt)",
            "used_last_minute": minute, "limit_minute": rpm or None, "by_kind": {r[0]: r[1] for r in rows},
            "tokens_today": sum(r[2] or 0 for r in rows),
            "reset_at": time.strftime("%H:%M %d/%m", time.localtime(d0 + 86400)),
            "nlu": "Qwen: " + who["nlu"] if who["nlu"] else "Gemini",
            "write": "Qwen: " + who["write"] if who["write"] else "Gemini"}
