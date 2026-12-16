"""Persistent memory có provenance (M4 - Learn).

Mỗi knowledge item lưu: content, source_agent, version, timestamp, ttl, confidence.
  * get(key)       : trả item còn hạn; item hết TTL coi là stale -> None (buộc refresh)
  * put(...)       : giải quyết xung đột bằng một thứ tự TOÀN PHẦN, không dựa vào giờ máy:
                       1. version cao hơn thắng (bên gửi chủ động nâng phiên bản)
                       2. cùng version -> lamport lớn hơn thắng (xảy ra sau theo quan hệ nhân quả)
                       3. cùng lamport -> confidence cao hơn thắng
                       4. vẫn hòa     -> so source_agent (tie-break tất định)
                     Vì là thứ tự toàn phần nên nhận các cập nhật theo BẤT KỲ thứ tự nào cũng ra cùng
                     một kết quả (giống LWW-register / CRDT) -> các bản sao hội tụ.
Lưu ra file JSON (ghi atomically) nên agent khởi động lại vẫn nhớ.
"""

import json
import os
import threading
import time

import config
import lamport as lclock

_PATH = os.path.join(config.STATE_DIR, "memory.json")
_lock = threading.Lock()


def _load():
    if not os.path.exists(_PATH):
        return {}
    try:
        with open(_PATH, encoding="utf-8") as f:
            return json.load(f)
    except ValueError:
        return {}


def _save(data):
    tmp = _PATH + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
    os.replace(tmp, _PATH)


def get(key, allow_stale=False):
    with _lock:
        item = _load().get(key)
    if not item:
        return None
    if not allow_stale and item.get("ttl") and time.time() > item["timestamp"] + item["ttl"]:
        return None
    return item


def _rank(item):
    return (int(item.get("version", 1)), int(item.get("lamport") or 0), float(item.get("confidence", 0)),
            str(item.get("source_agent", "")))


def put(key, content, source_agent, confidence=0.5, ttl=None, version=1, lamport=None):
    try:
        lam = int(lamport) if lamport is not None else lclock.tick()
    except (TypeError, ValueError):
        lam = lclock.tick()
    new = {"content": content, "source_agent": source_agent, "version": version, "lamport": lam,
           "timestamp": time.time(), "ttl": ttl, "confidence": confidence}
    with _lock:
        data = _load()
        old = data.get(key)
        if old:
            old_expired = old.get("ttl") and time.time() > old["timestamp"] + old["ttl"]
            if not old_expired and _rank(old) >= _rank(new):
                ov, nv = _rank(old), _rank(new)
                why = ("kept_old_higher_version" if ov[0] > nv[0] else
                       "kept_old_later_lamport" if ov[1] > nv[1] else
                       "kept_old_higher_confidence" if ov[2] > nv[2] else "kept_old_tiebreak")
                return old, why
        data[key] = new
        _save(data)
    return new, "stored"


def all_items():
    with _lock:
        return _load()
