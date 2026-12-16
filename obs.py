"""Observability tối thiểu: log có cấu trúc theo message_id / trace_id / latency.

Mỗi sự kiện được in ra màn hình và ghi thêm một dòng JSON vào logs/travel_agent.jsonl
để sau này gửi cho nhóm Observability (Team 4) hoặc tự dựng lại luồng request.
"""

import json
import os
import threading
from datetime import datetime, timezone

import config

_lock = threading.Lock()
os.makedirs(config.LOG_DIR, exist_ok=True)
_LOG_FILE = os.path.join(config.LOG_DIR, "travel_agent.jsonl")


def now_iso():
    return datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def log_event(event, **fields):
    record = {"ts": now_iso(), "agent_id": config.AGENT_ID, "event": event}
    record.update({k: v for k, v in fields.items() if v is not None})
    line = json.dumps(record, ensure_ascii=False)
    with _lock:
        short = " ".join("%s=%s" % (k, v) for k, v in record.items()
                         if k not in ("ts", "agent_id", "event") and not isinstance(v, (dict, list)))
        print("[%s] %-18s %s" % (record["ts"][11:19], event, short), flush=True)
        with open(_LOG_FILE, "a", encoding="utf-8") as f:
            f.write(line + "\n")
