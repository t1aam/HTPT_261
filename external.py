"""Nguồn dữ liệu công khai, dùng khi KHÔNG có agent nhóm khác trả lời (tầng fallback thứ 2):

    agent nhóm khác (Registry/Broker)  ->  API công khai (file này)  ->  memory stale  ->  knowledge nội bộ

  * Open-Meteo : dự báo thời tiết theo ngày (miễn phí, không cần key), theo tọa độ trung tâm điểm đến.
  * RSS báo    : VnExpress Du lịch, chỉ giữ tin có nhắc tới điểm đến (không chèn tin không liên quan).

Mỗi nguồn có timeout ngắn, cache trong RAM và circuit breaker đơn giản: lỗi liên tiếp
-> tạm ngắt nguồn đó một lúc (không làm chậm request sau), hết thời gian ngắt thì thử lại.
"""

import json
import os
import re
import threading
import time
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from email.utils import parsedate_to_datetime

import knowledge as kb
from obs import log_event

TIMEOUT_S = 5
UA = "travel-agent-mi4304/1.0 (student project)"

# ------------------------------------------------------------------ circuit breaker
_lock = threading.Lock()
_breaker = {}          # name -> {"fails": n, "open_until": ts}
FAIL_THRESHOLD = 2
OPEN_SECONDS = 60


def breaker_state():
    now = time.time()
    with _lock:
        return {k: ("open" if v["open_until"] > now else "closed") for k, v in _breaker.items()}


def _allowed(name):
    with _lock:
        b = _breaker.get(name)
        return not b or b["open_until"] <= time.time()


def _record(name, ok, error=None):
    with _lock:
        b = _breaker.setdefault(name, {"fails": 0, "open_until": 0})
        if ok:
            b["fails"] = 0
            b["open_until"] = 0
            return
        b["fails"] += 1
        if b["fails"] >= FAIL_THRESHOLD:
            b["open_until"] = time.time() + OPEN_SECONDS
            log_event("breaker.open", source=name, open_s=OPEN_SECONDS, error=str(error)[:120])


def _get(url, name):
    if not _allowed(name):
        raise RuntimeError("circuit open: %s" % name)
    req = urllib.request.Request(url, headers={"User-Agent": UA})
    try:
        # Fault injection cho demo: FAULT_BLOCK=open-meteo,rss-vnexpress -> giả lập nguồn đó sập
        if name in os.environ.get("FAULT_BLOCK", "").split(","):
            raise ConnectionError("FAULT_BLOCK: giả lập %s không truy cập được" % name)
        with urllib.request.urlopen(req, timeout=TIMEOUT_S) as resp:
            data = resp.read()
        _record(name, True)
        return data
    except Exception as err:
        _record(name, False, err)
        raise


# ------------------------------------------------------------------ Open-Meteo
WMO_VI = {0: "trời quang", 1: "ít mây", 2: "có mây", 3: "nhiều mây", 45: "sương mù", 48: "sương mù",
          51: "mưa phùn nhẹ", 53: "mưa phùn", 55: "mưa phùn dày", 61: "mưa nhỏ", 63: "mưa vừa",
          65: "mưa to", 80: "mưa rào nhẹ", 81: "mưa rào", 82: "mưa rào lớn", 95: "giông",
          96: "giông kèm mưa đá", 99: "giông kèm mưa đá"}


def center(dest):
    if dest.get("center"):                     # điểm đại diện tính sẵn (khu chính, không bị điểm ở xa kéo lệch)
        return tuple(dest["center"])
    pts = [(a["lat"], a["lon"]) for a in dest["attractions"] if a.get("lat") and a.get("lon")]
    if not pts:
        return None
    return round(sum(p[0] for p in pts) / len(pts), 3), round(sum(p[1] for p in pts) / len(pts), 3)


def open_meteo_forecast(dest, days=3):
    """Dự báo `days` ngày tới. Ngày được coi là mưa nếu lượng mưa >= 5mm, hoặc >= 2.5mm kèm xác suất >= 70%
    (mưa phùn vài mm không đáng đổi lịch, chỉ nhắc mang ô)."""
    c = center(dest)
    if not c:
        raise RuntimeError("không có tọa độ cho %s" % dest["id"])
    days = max(1, min(int(days), 7))
    q = urllib.parse.urlencode({
        "latitude": c[0], "longitude": c[1], "timezone": "Asia/Bangkok", "forecast_days": days,
        "daily": "weather_code,temperature_2m_max,temperature_2m_min,precipitation_sum,"
                 "precipitation_probability_max"})
    raw = json.loads(_get("https://api.open-meteo.com/v1/forecast?" + q, "open-meteo"))
    d = raw["daily"]
    out = []
    for i, day in enumerate(d["time"]):
        rain = d["precipitation_sum"][i] or 0
        prob = d["precipitation_probability_max"][i] or 0
        out.append({"date": day, "desc": WMO_VI.get(d["weather_code"][i], "mã %s" % d["weather_code"][i]),
                    "tmin": d["temperature_2m_min"][i], "tmax": d["temperature_2m_max"][i],
                    "rain_mm": rain, "rain_prob": prob,
                    "rainy": rain >= 5 or (rain >= 2.5 and prob >= 70)})
    rainy_days = sum(1 for x in out if x["rainy"])
    return {"provider": "open-meteo", "lat": c[0], "lon": c[1], "daily": out,
            "rainy_days": rainy_days, "rainy": rainy_days * 2 > len(out)}


# ------------------------------------------------------------------ RSS du lịch
RSS_FEEDS = [("vnexpress", "https://vnexpress.net/rss/du-lich.rss")]
_rss_cache = {}        # url -> (ts, items)
RSS_TTL = 1800


def _rss_items(name, url):
    hit = _rss_cache.get(url)
    if hit and time.time() - hit[0] < RSS_TTL:
        return hit[1]
    root = ET.fromstring(_get(url, "rss-" + name))
    items = []
    for it in root.iter("item"):
        title = (it.findtext("title") or "").strip()
        desc = (it.findtext("description") or "")
        if "</br>" in desc:
            desc = desc.split("</br>", 1)[1]
        try:
            published = parsedate_to_datetime(it.findtext("pubDate") or "").strftime("%d/%m")
        except (TypeError, ValueError):
            published = None
        items.append({"title": title, "summary": desc.strip()[:200], "link": (it.findtext("link") or "").strip(),
                      "published": published, "feed": name})
    _rss_cache[url] = (time.time(), items)
    return items


def mentions(dest, text):
    """Bài có nhắc tới điểm đến không (so khớp theo từ, không dấu)."""
    def words(s):
        return " %s " % re.sub(r"[^a-z0-9]+", " ", kb.norm(s)).strip()
    t = words(text)
    names = {words(dest["name"])} | {words(a) for a in dest.get("aliases", []) if len(a) >= 4}
    return any(n.strip() and n in t for n in names)


def rss_travel_news(dest, limit=3):
    found, errors = [], []
    for name, url in RSS_FEEDS:
        try:
            for it in _rss_items(name, url):
                if mentions(dest, it["title"] + " " + it["summary"]):
                    found.append(it)
        except Exception as err:
            errors.append("%s: %s" % (name, err))
    if errors and not found:
        raise RuntimeError("; ".join(errors))
    return found[:limit]
