"""Đồng hồ logic Lamport (Time & Ordering).

Giờ máy của các nhóm lệch nhau, nên không dùng được để biết sự kiện nào xảy ra trước.
Lamport clock cho một thứ tự nhất quán với quan hệ nhân quả:
  * tick()          : trước mỗi sự kiện cục bộ / mỗi lần gửi tin  -> L = L + 1
  * observe(remote) : khi nhận tin mang lamport của bên gửi        -> L = max(L, remote) + 1
Nếu a gây ra b (a gửi tin, b là lúc nhận tin đó) thì L(a) < L(b).

Giá trị được lưu xuống đĩa (STATE_DIR/lamport-<agent_id>.json) nên agent khởi động lại
đồng hồ không bị lùi -> không phá thứ tự đã công bố cho agent khác.
Mỗi agent_id (agent chính, client test) có file riêng.
"""

import json
import os
import threading

import config

_lock = threading.Lock()
_clocks = {}          # agent_id -> int


def _path(agent_id):
    return os.path.join(config.STATE_DIR, "lamport-%s.json" % agent_id)


def _load(agent_id):
    if agent_id not in _clocks:
        try:
            with open(_path(agent_id), encoding="utf-8") as f:
                _clocks[agent_id] = int(json.load(f).get("lamport", 0))
        except (OSError, ValueError):
            _clocks[agent_id] = 0
    return _clocks[agent_id]


def _save(agent_id, value):
    tmp = _path(agent_id) + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump({"lamport": value}, f)
    os.replace(tmp, _path(agent_id))


def tick(agent_id=None):
    agent_id = agent_id or config.AGENT_ID
    with _lock:
        value = _load(agent_id) + 1
        _clocks[agent_id] = value
        _save(agent_id, value)
    return value


def observe(remote, agent_id=None):
    """Gặp lamport của tin nhận được. remote không hợp lệ -> coi như sự kiện cục bộ."""
    agent_id = agent_id or config.AGENT_ID
    try:
        remote = int(remote)
    except (TypeError, ValueError):
        remote = 0
    with _lock:
        value = max(_load(agent_id), remote) + 1
        _clocks[agent_id] = value
        _save(agent_id, value)
    return value


def now(agent_id=None):
    with _lock:
        return _load(agent_id or config.AGENT_ID)
