"""Logic nghiệp vụ + phối hợp multi-agent của Travel Agent.

Luồng travel_plan:
  1. Hiểu yêu cầu  (payload có cấu trúc, hoặc text -> Qwen local -> fallback rule-based)
  2. Song song:
       - Thời tiết : memory cache -> Registry discover(weather_forecast) -> gọi provider
                     (qua Broker nếu endpoint là pull.invalid, qua HTTP nếu là URL thật)
                     -> failover provider kế tiếp -> fallback dữ liệu khí hậu nội bộ
       - Tin tức   : gửi tin cho agent tin_tuc qua Broker (timeout)
  3. Kết hợp với knowledge riêng (điểm đến, chi phí) -> lịch trình
  4. status = ok | partial (nếu có nguồn ngoài lỗi) ; LLM viết câu trả lời
"""

import json
import re
import threading
import time
import urllib.request
from collections import Counter
from datetime import datetime

import config
import external
import knowledge as kb
import llm
import memory
import registry_client
import retrieval
from obs import log_event


class Ctx:
    """Ngữ cảnh một request: broker để delegate, trace để Observability lần theo."""

    def __init__(self, broker=None, trace_id=None, conversation_id=None, requester=None, deadline=None,
                 lamport=None):
        self.broker = broker
        self.trace_id = trace_id
        self.conversation_id = conversation_id
        self.requester = requester
        self.deadline = deadline          # epoch giây: bên gọi chờ tới lúc này (None = không giới hạn)
        self.lamport = lamport            # lamport của tin yêu cầu (để ghi kèm tri thức học được)

    def budget(self, default, reserve=None):
        """Thời gian còn được dùng cho một bước con = min(mặc định, phần còn lại tới deadline - dự trữ).
        Truyền deadline xuống agent con: không chờ một agent khác lâu hơn chính bên gọi mình chờ."""
        if not self.deadline:
            return default
        reserve = config.DEADLINE_RESERVE_S if reserve is None else reserve
        return max(0.0, min(default, self.deadline - time.time() - reserve))


# ------------------------------------------------------------------ delegate
def _budget_or_fail(ctx, default):
    t = ctx.budget(default)
    if t < 1:
        raise TimeoutError("hết ngân sách thời gian trước deadline của bên gọi")
    return t


def _invoke_provider(provider, body, ctx):
    endpoint = provider.get("endpoint") or ""
    timeout = _budget_or_fail(ctx, config.DELEGATE_TIMEOUT)
    if endpoint.startswith("http") and "pull.invalid" not in endpoint:
        req = urllib.request.Request(endpoint, data=json.dumps(body).encode("utf-8"),
                                     headers={"Content-Type": "application/json"}, method="POST")
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            data = json.loads(resp.read())
        return data.get("output", data)
    if ctx.broker is None:
        raise RuntimeError("không có broker để gọi agent pull")
    env = ctx.broker.request(provider["agent_id"], body, timeout=timeout,
                             conversation_id=ctx.conversation_id, trace_id=ctx.trace_id)
    payload = env.get("payload", {})
    if payload.get("status") == "error":
        raise RuntimeError(payload.get("error", "provider báo lỗi"))
    return payload.get("output", payload)


def get_weather(dest, ctx, month=None, days=3):
    """agent thời tiết nhóm khác -> Open-Meteo -> memory stale -> khí hậu nội bộ.
    Hỏi cho một tháng khác tháng hiện tại thì dự báo vô nghĩa -> dùng khí hậu theo tháng (không phải lỗi)."""
    now_month = datetime.now().month
    if month and int(month) != now_month:
        return {"status": "climate", "source": "%s/knowledge" % config.AGENT_ID,
                "data": {"climate": dest["climate"], "assessment": kb.month_assessment(dest, int(month))}}
    key = "weather:" + dest["id"]
    cached = memory.get(key)
    if cached and cached["source_agent"] != "open-meteo":     # kiến thức học từ agent khác, còn hạn
        return {"status": "ok", "source": "memory<-%s" % cached["source_agent"],
                "data": cached["content"]}
    errors = []
    try:
        providers = registry_client.discover_any(config.WEATHER_CAPABILITIES, "weather")
    except Exception as err:
        providers = []
        errors.append("registry: %s" % err)
    city = kb.norm(dest["name"] if dest["id"] in kb.NLU_IDS else dest["names"][0].rstrip("~!")).title()
    for p in providers:                           # failover lần lượt từng provider
        caps = p.get("capabilities") if isinstance(p.get("capabilities"), list) else []
        cap = next((c for c in config.WEATHER_CAPABILITIES if c in caps), config.WEATHER_CAPABILITY)
        body = {"capability": cap, "input": {"city": city, "city_vi": dest["name"], "days": days},
                "text": "Dự báo thời tiết %s %d ngày tới" % (dest["name"], days)}
        try:
            out = _invoke_provider(p, body, ctx)
            memory.put(key, out, source_agent=p["agent_id"], confidence=0.8,
                       ttl=config.WEATHER_CACHE_TTL)
            return cross_check_weather({"status": "ok", "source": p["agent_id"], "data": out}, dest, ctx, days)
        except Exception as err:
            errors.append("%s: %s" % (p["agent_id"], err))
            log_event("delegate.failover", provider=p["agent_id"], error=str(err),
                      trace_id=ctx.trace_id)
    if cached:                                    # không có agent nào -> dùng lại kết quả API còn hạn
        return {"status": "ok", "source": "memory<-open-meteo", "data": cached["content"],
                "errors": errors or ["không có weather agent ONLINE trong Registry"]}
    try:                                          # tầng 2: API công khai
        out = external.open_meteo_forecast(dest, 7)      # luôn lấy 7 ngày, cắt theo chuyến khi dùng
        memory.put(key, out, source_agent="open-meteo", confidence=0.7, ttl=config.WEATHER_CACHE_TTL)
        log_event("weather.public_api", provider="open-meteo", destination=dest["id"],
                  rainy_days=out["rainy_days"], trace_id=ctx.trace_id)
        return {"status": "ok", "source": "open-meteo", "data": out,
                "errors": errors or ["không có weather agent ONLINE trong Registry"]}
    except Exception as err:
        errors.append("open-meteo: %s" % err)
        log_event("delegate.failover", provider="open-meteo", error=str(err), trace_id=ctx.trace_id)
    stale = memory.get(key, allow_stale=True)
    if stale:
        return {"status": "stale", "source": "memory(stale)<-%s" % stale["source_agent"],
                "data": stale["content"], "errors": errors}
    month = datetime.now().month
    return {"status": "fallback", "source": "%s/knowledge" % config.AGENT_ID,
            "data": {"climate": dest["climate"], "assessment": kb.month_assessment(dest, month)},
            "errors": errors or ["không có weather provider ONLINE trong Registry"]}


_RAIN_NO = re.compile(r"không mưa|ít mưa|khô ráo|no rain|\bdry\b")
_RAIN_YES = re.compile(r"mưa|rain|storm|shower|drizzle|bão|giông|thunder")
_SUNNY = re.compile(r"nắng|sunny|\bclear\b")


def rain_verdict(data, days=3):
    """Quy output thời tiết (mỗi nhóm một định dạng) về một câu trả lời so sánh được:
    True = phần lớn các ngày mưa đáng kể, False = không, None = không đủ thông tin."""
    if isinstance(data, dict):
        daily = data.get("daily") or data.get("forecast") or data.get("days")
        if isinstance(daily, list):
            flags = []
            for x in daily[:days]:
                if not isinstance(x, dict):
                    continue
                try:
                    if "rainy" in x:
                        flags.append(bool(x["rainy"]))
                    elif "rain_prob" in x or "precipitation_probability" in x:
                        flags.append(float(x.get("rain_prob", x.get("precipitation_probability"))) >= 60)
                    elif "rain_mm" in x or "precipitation" in x:
                        flags.append(float(x.get("rain_mm", x.get("precipitation"))) >= 2)
                except (TypeError, ValueError):
                    continue
            if flags:
                return sum(flags) * 2 > len(flags)
    text = json.dumps(data, ensure_ascii=False).lower() if not isinstance(data, str) else data.lower()
    if _RAIN_NO.search(text):
        return False
    if _RAIN_YES.search(text):            # "mưa nắng thất thường" -> vẫn tính là có mưa
        return True
    if _SUNNY.search(text):
        return False
    return None


def cross_check_weather(result, dest, ctx, days):
    """Đối chiếu dự báo của agent khác với Open-Meteo (đọc từ 2 nguồn độc lập rồi hòa giải).
      * khớp      -> ghi consensus (tăng độ tin cậy)
      * lệch nhau -> ghi conflict + quyết định theo hướng AN TOÀN: coi như có mưa (lên lịch trong nhà
                    sai thì chỉ hơi phí, lên lịch ngoài trời sai thì hỏng chuyến) và nói rõ cho người dùng.
    Không đủ thời gian / Open-Meteo lỗi -> giữ nguyên kết quả của agent khác."""
    if ctx.budget(5) < 2:
        return result
    try:
        om = external.open_meteo_forecast(dest, 7)
    except Exception as err:
        result["cross_check"] = {"with": "open-meteo", "result": "unavailable", "error": str(err)[:120]}
        return result
    a, b = rain_verdict(result["data"], days), rain_verdict(om, days)
    if a is None or b is None:
        result["cross_check"] = {"with": "open-meteo", "result": "not_comparable"}
        return result
    if a == b:
        result["consensus"] = [result["source"], "open-meteo"]
        log_event("weather.consensus", destination=dest["id"], rainy=a, sources=",".join(result["consensus"]),
                  trace_id=ctx.trace_id)
        return result
    result["conflict"] = {"field": "rain", "values": {result["source"]: a, "open-meteo": b},
                          "decision": True, "resolution": "conservative",
                          "reason": "hai nguồn không thống nhất về mưa -> chọn phương án an toàn"}
    result["alt_data"] = om
    log_event("weather.conflict", destination=dest["id"], values=result["conflict"]["values"],
              decision="assume_rain", trace_id=ctx.trace_id)
    return result


def get_news(dest, ctx):
    """news agent nhóm khác -> RSS báo du lịch -> memory stale. Chỉ giữ tin CÓ nhắc tới điểm đến."""
    body = {"text": "du lich " + dest["name"], "query": "du lịch " + dest["name"],
            "capability": config.NEWS_CAPABILITY, "input": {"keyword": dest["name"]}}
    # Discovery qua Registry trước (không hard-code); agent mặc định chỉ là dự phòng cuối.
    candidates = []
    if ctx.broker is not None:
        try:
            candidates = [p["agent_id"] for p in registry_client.discover_any(config.NEWS_CAPABILITIES, "news")]
        except Exception as err:
            log_event("registry.discover.error", capability=config.NEWS_CAPABILITY, error=str(err))
        if config.NEWS_AGENT and config.NEWS_AGENT not in candidates:
            candidates.append(config.NEWS_AGENT)
    errors = []
    for agent_id in candidates:                   # failover lần lượt
        try:
            env = ctx.broker.request(agent_id, body, timeout=_budget_or_fail(ctx, config.DELEGATE_TIMEOUT),
                                     conversation_id=ctx.conversation_id, trace_id=ctx.trace_id)
            payload = env.get("payload", {})
            out = payload.get("output", payload)
            articles = out.get("articles", []) if isinstance(out, dict) else []
            relevant = [a for a in articles
                        if external.mentions(dest, json.dumps(a, ensure_ascii=False))]
            if not relevant:                      # trả lời được nhưng không có tin về điểm đến
                errors.append("%s: %d tin, không tin nào về %s" % (agent_id, len(articles), dest["name"]))
                log_event("news.irrelevant", provider=agent_id, articles=len(articles),
                          destination=dest["id"], trace_id=ctx.trace_id)
                continue
            memory.put("news:" + dest["id"], relevant, source_agent=env.get("from"),
                       confidence=0.6, ttl=3600)
            return {"status": "ok", "source": env.get("from"), "articles": relevant[:5]}
        except Exception as err:
            errors.append("%s: %s" % (agent_id, err))
            log_event("delegate.failover", provider=agent_id, error=str(err), trace_id=ctx.trace_id)
    try:                                          # tầng 2: RSS báo du lịch
        found = external.rss_travel_news(dest)
        if found:
            memory.put("news:" + dest["id"], found, source_agent="vnexpress-rss", confidence=0.7, ttl=3600)
        log_event("news.public_rss", destination=dest["id"], found=len(found), trace_id=ctx.trace_id)
        return {"status": "ok" if found else "no_match", "source": "vnexpress-rss",
                "articles": found, "errors": errors}
    except Exception as err:
        errors.append("rss: %s" % err)
        log_event("delegate.failover", provider="rss", error=str(err), trace_id=ctx.trace_id)
    cached = memory.get("news:" + dest["id"], allow_stale=True)
    if cached:
        return {"status": "stale", "source": "memory<-%s" % cached["source_agent"],
                "articles": cached["content"], "errors": errors}
    return {"status": "unavailable", "source": None, "errors": errors or ["không có news agent"]}


def _texts(x, limit=3):
    """Rút tối đa `limit` câu ngắn từ output của agent khác (mỗi nhóm trả một định dạng khác nhau)."""
    if isinstance(x, str):
        return [x.strip()[:300]] if x.strip() else []
    if isinstance(x, list):
        out = []
        for it in x:
            if isinstance(it, dict):
                it = it.get("name") or it.get("title") or it.get("dish") or it.get("text") or ""
            if isinstance(it, str) and it.strip():
                out.append(it.strip()[:120])
        return out[:limit]
    if isinstance(x, dict):
        for k in ("recommendations", "foods", "dishes", "restaurants", "items", "results", "answer", "text"):
            if x.get(k):
                return _texts(x[k], limit)
        if isinstance(x.get("output"), (dict, list, str)):
            return _texts(x["output"], limit)
    return []


def get_food(dest, ctx):
    """Food Agent (nhóm 8) gợi ý ăn uống. Không bắt buộc: không có / lỗi -> bỏ qua, không làm request suy giảm."""
    if ctx.broker is None:
        return {"status": "skipped"}
    try:
        providers = registry_client.discover_any(config.FOOD_CAPABILITIES, "food")
    except Exception as err:
        return {"status": "skipped", "errors": ["registry: %s" % err]}
    if not providers:
        return {"status": "none"}
    body = {"capability": providers[0].get("capabilities", [config.FOOD_CAPABILITIES[0]])[0]
            if isinstance(providers[0].get("capabilities"), list) and providers[0]["capabilities"]
            else config.FOOD_CAPABILITIES[0],
            "text": "Gợi ý món ăn, quán ăn đặc sản ở %s" % dest["name"],
            "input": {"location": dest["name"], "city": dest["name"], "query": "đặc sản " + dest["name"]}}
    errors = []
    for p in providers[:2]:
        try:
            env = ctx.broker.request(p["agent_id"], body, timeout=_budget_or_fail(ctx, config.FOOD_TIMEOUT),
                                     conversation_id=ctx.conversation_id, trace_id=ctx.trace_id)
            payload = env.get("payload", {})
            if payload.get("status") == "error":
                raise RuntimeError(payload.get("error", "provider báo lỗi"))
            tips = _texts(payload.get("output", payload)) or _texts(payload.get("answer"))
            if tips:
                memory.put("food:" + dest["id"], tips, source_agent=p["agent_id"], confidence=0.6, ttl=86400)
                return {"status": "ok", "source": p["agent_id"], "tips": tips}
            errors.append("%s: trả lời rỗng" % p["agent_id"])
        except Exception as err:
            errors.append("%s: %s" % (p["agent_id"], err))
            log_event("delegate.failover", provider=p["agent_id"], error=str(err), trace_id=ctx.trace_id)
    return {"status": "unavailable", "errors": errors}


def _weather_lines(out):
    lines = _weather_lines_base(out)
    w = out.get("weather") or {}
    c = w.get("conflict")
    if c:
        vals = ", ".join("%s: %s" % (k, "mưa" if v else "không mưa") for k, v in c["values"].items())
        lines.append("Lưu ý: các nguồn thời tiết không thống nhất (%s), nên mình lên lịch theo hướng an toàn "
                     "(ưu tiên điểm trong nhà, nhớ mang áo mưa)." % vals)
    elif w.get("consensus"):
        lines.append("Dự báo đã được đối chiếu %d nguồn độc lập (%s): khớp nhau." % (
            len(w["consensus"]), ", ".join(w["consensus"])))
    return lines


def _weather_lines_base(out):
    w = out["weather"]
    data = w.get("data") if isinstance(w.get("data"), dict) else {}
    adjust = " Đã ưu tiên điểm trong nhà." if out["rain_adjusted"] else ""
    try:                                                      # dự báo theo ngày dạng Open-Meteo
        days = ["%s/%s %s %.0f–%.0f°C, mưa %d%%" % (x["date"][8:10], x["date"][5:7], x["desc"], x["tmin"],
                                                    x["tmax"], x["rain_prob"])
                for x in (data.get("daily") or [])[:out.get("forecast_days") or out["days"]]]
    except (KeyError, TypeError, ValueError):                 # agent khác trả định dạng khác -> in gọn
        days = []
        txt = json.dumps(data, ensure_ascii=False)[:200]
        return ["Thời tiết [nguồn %s]: %s.%s" % (w.get("source"), txt, adjust)]
    if days:
        src = w.get("source")
        lines = ["Dự báo thời tiết [nguồn %s]: %s." % (src, "; ".join(days))]
        trip = data["daily"][:out.get("forecast_days") or out["days"]]
        if out.get("no_plan"):                                # chỉ hỏi thời tiết, không có lịch trình để đổi
            if out["rain_adjusted"]:
                lines.append("Phần lớn những ngày tới mưa đáng kể: nên mang áo mưa, ưu tiên hoạt động trong nhà.")
            elif any(x["rain_mm"] > 0 for x in trip):
                lines.append("Có mưa phùn/mưa rải rác, nên mang ô hoặc áo mưa mỏng.")
            else:
                lines.append("Những ngày tới gần như không mưa, thuận lợi cho hoạt động ngoài trời.")
            return lines
        if out["rain_adjusted"]:
            lines.append("Phần lớn các ngày mưa đáng kể:%s" % adjust)
        else:
            if "mùa mưa" in out.get("month_assessment", ""):
                # Xung đột nguồn: khí hậu nội bộ nói mùa mưa, dự báo thật nói ít mưa -> ưu tiên dữ liệu mới hơn
                wet = any(x["rain_prob"] >= 50 for x in trip)
                lines.append("Lưu ý: theo khí hậu thì đây là mùa mưa, nhưng dự báo thực tế những ngày tới %s "
                             "nên vẫn giữ lịch ngoài trời (ưu tiên dữ liệu mới hơn)."
                             % ("chỉ mưa nhẹ, không mưa lớn" if wet else "ít mưa"))
            if any(x["rain_mm"] > 0 for x in trip):
                lines.append("Có mưa phùn/mưa rải rác, nên mang ô hoặc áo mưa mỏng.")
        return lines
    if w["status"] == "climate":
        return ["Thời tiết tháng %s [khí hậu, nguồn %s]: %s.%s" % (out["month"], w.get("source"),
                                                                  out["month_assessment"].rstrip("."), adjust)]
    return ["Thời tiết [%s, nguồn %s]%s" % (w["status"], w.get("source"), adjust or ".")]


def _food_lines(out):
    f = out.get("food") or {}
    if f.get("tips"):
        return ["Gợi ý ăn uống [nguồn %s]: %s" % (f.get("source"), "; ".join(f["tips"]))]
    return []


def _news_lines(out):
    n = out["news"]
    arts = n.get("articles") or []
    if arts:
        def fmt(a):
            if isinstance(a, dict):
                return a.get("title", "") + (" (%s)" % a["published"] if a.get("published") else "")
            return str(a)
        return ["Tin du lịch liên quan [nguồn %s]: %s" % (n.get("source"), "; ".join(fmt(a) for a in arts[:3]))]
    if n.get("status") == "no_match":
        return ["Chưa có tin du lịch mới về %s [đã kiểm tra %s]." % (out["destination"], n.get("source"))]
    return ["Tin tức: không lấy được (%s)." % n.get("status")]


def _is_rainy(weather, dest, month, days=3):
    if weather.get("conflict"):                      # đã hòa giải xung đột -> dùng quyết định đó
        return weather["conflict"]["decision"]
    data = weather.get("data") or {}
    daily = data.get("daily") if isinstance(data, dict) else None
    if isinstance(daily, list) and daily and all(isinstance(x, dict) and "rainy" in x for x in daily):
        trip = daily[:days]                          # dự báo thật: quá nửa số ngày của chuyến mưa đáng kể
        return sum(1 for x in trip if x["rainy"]) * 2 > len(trip)
    text = kb.norm(json.dumps(data, ensure_ascii=False))
    if weather["status"] in ("ok", "stale") and any(w in text for w in ("rain", "mua", "storm", "bao")):
        return True
    return month in dest["rainy_months"]


# ------------------------------------------------------------------ capabilities
def _stops(inp):
    """Danh sách id các nơi người dùng nêu đích danh (>= 2 nơi), nhận cả tên lẫn id."""
    ids = []
    for x in inp.get("stops") or []:
        d = kb.get_destination(x if isinstance(x, str) else "")
        if d and d["id"] not in ids:
            ids.append(d["id"])
    return ids[:8] if len(ids) > 1 else None


def _province_info(dest, province_id=None):
    p = kb.province_of(dest)
    return {"name": p["name"], "merged_from": p["merged_from"],
            "other_destinations": [d["name"] for d in kb.siblings(dest)]} if p else None


def cap_travel_plan(inp, ctx):
    dest = kb.get_destination(inp.get("destination", ""))
    if not dest:
        return "error", {"error": "Không xác định được điểm đến",
                         "supported_destinations": [d["name"] for d in kb.DESTINATIONS]}, []
    stops = _stops(inp)
    if stops:
        dest = kb.get_destination(stops[0])
    default_days = sum(kb.get_destination(i)["days"][1] for i in stops) if stops else dest["days"][1]
    days = max(1, min(int(inp.get("days") or default_days), kb.MAX_DAYS))
    month = int(inp.get("month") or datetime.now().month)
    people = max(1, int(inp.get("people") or 1))
    budget = kb.estimate_budget(dest, days, people, inp.get("style"), inp.get("budget_vnd"), month,
                                inp.get("origin"), stops)
    budget["alternatives"] = _cheaper(budget, inp, month)
    route = [(kb.get_destination(r["id"]), r["days"]) for r in budget["route"]]
    first_days = route[0][1]

    results = {}
    threads = [threading.Thread(target=lambda: results.__setitem__(
                   "weather", get_weather(dest, ctx, inp.get("month"), first_days))),
               threading.Thread(target=lambda: results.__setitem__("news", get_news(dest, ctx))),
               threading.Thread(target=lambda: results.__setitem__("food", get_food(dest, ctx)))]
    for t in threads:
        t.start()
    join_until = time.time() + ctx.budget(config.DELEGATE_TIMEOUT * 3)
    for t in threads:
        t.join(max(0.0, join_until - time.time()))
    weather = results.get("weather", {"status": "timeout"})
    news = results.get("news", {"status": "timeout"})
    food = results.get("food", {"status": "timeout"})

    rainy = _is_rainy(weather, dest, month, first_days)
    # Dự báo chỉ có cho chặng đầu; các chặng sau dùng mùa mưa theo tháng
    rain = [rainy] + [month in d["rainy_months"] for d, _ in route[1:]]
    itinerary, _ = kb.build_trip(route, rain, kb.pricing.TICKET_CAP[budget["style"]])
    output = {
        "destination": " - ".join(d["name"] for d, _ in route) if len(route) > 1 else dest["name"],
        "days": days, "month": month, "people": people, "forecast_days": first_days, "route": budget["route"],
        "days_asked": int(inp.get("days") or days), "tour": inp.get("tour"), "stops_asked": bool(stops),
        "month_assessment": kb.month_assessment(dest, month),
        "rain_adjusted": rainy,
        "itinerary": itinerary,
        "budget": budget,
        "weather": weather, "news": news, "food": food, "tips": dest["tips"],
        "context": kb.travel_context(dest, month),
        "suggested_days": dest["days"],
    }
    if inp.get("province"):
        output["province"] = _province_info(dest, inp["province"])
    output["max_jump_km"] = kb.itinerary_max_jump_km(output["itinerary"], [d for d, _ in route])
    sources = [config.AGENT_ID + "/knowledge", weather.get("source"), news.get("source"), food.get("source")]
    # ok: có dữ liệu thật (agent khác hoặc API công khai; "climate"/"no_match" là kết quả hợp lệ).
    # partial: phải lùi về memory cũ / knowledge nội bộ / không có -> ghi rõ trong degraded.
    healthy = {"weather": ("ok", "climate"), "news": ("ok", "no_match")}
    output["degraded"] = ["%s:%s" % (k, v["status"]) for k, v in (("weather", weather), ("news", news))
                          if v["status"] not in healthy[k]]
    output["delegation_errors"] = ((weather.get("errors") or []) + (news.get("errors") or [])
                                   + (food.get("errors") or []))
    status = "partial" if output["degraded"] else "ok"
    return status, output, list(dict.fromkeys(s for s in sources if s))


def cap_destination_info(inp, ctx):
    dest = kb.get_destination(inp.get("destination", ""))
    if not dest:
        return "error", {"error": "Không xác định được điểm đến",
                         "supported_destinations": [d["name"] for d in kb.DESTINATIONS]}, []
    out = kb.destination_info(dest, inp.get("month"))
    sources = [config.AGENT_ID + "/knowledge"]
    if inp.get("ask_weather"):                        # "thời tiết X tuần này" -> lấy dự báo thật
        days = max(1, min(int(inp.get("days") or 3), 7))
        month = int(inp.get("month") or datetime.now().month)
        w = get_weather(dest, ctx, inp.get("month"), days)
        out.update({"weather": w, "days": days, "month": month, "no_plan": True,
                    "month_assessment": out.get("month_assessment") or kb.month_assessment(dest, month),
                    "rain_adjusted": _is_rainy(w, dest, month, days), "destination": dest["name"]})
        if w.get("source"):
            sources.append(w["source"])
        if w["status"] not in ("ok", "climate"):
            return "partial", out, sources
    return "ok", out, sources


WEATHER_Q = re.compile(r"thoi tiet|du bao|nhiet do|bao nhieu do|co mua|troi mua|mua khong|mua nhieu|nang khong|"
                       r"co nang|nang dep|lanh khong|co lanh|lanh lam|nong khong|\bret\b|co bao\b(?! tang)|bao khong|tuyet khong|"
                       r"co tuyet")


def cap_budget(inp, ctx):
    dest = kb.get_destination(inp.get("destination", ""))
    if not dest:
        return "error", {"error": "Không xác định được điểm đến"}, []
    stops = _stops(inp)
    out = kb.estimate_budget(dest, int(inp.get("days") or dest["days"][1]), int(inp.get("people") or 1),
                             inp.get("style"), inp.get("budget_vnd"), inp.get("month"), inp.get("origin"), stops)
    out["destination"] = " - ".join(r["name"] for r in out["route"])
    out["alternatives"] = _cheaper(out, inp, inp.get("month") or datetime.now().month)
    return "ok", out, [config.AGENT_ID + "/knowledge"]


def _recommend(inp, month, limit=5):
    return kb.recommend(month, inp.get("budget_vnd"), int(inp["days"]) if inp.get("days") else None,
                        inp.get("people"), inp.get("origin"), inp.get("tags"), inp.get("region"),
                        inp.get("climate"), inp.get("style") if inp.get("style") in kb.STYLES else None, limit)


def _cheaper(budget, inp, month):
    """Vượt ngân sách -> vài nơi khác vừa tiền với cùng số ngày, số người, nơi xuất phát."""
    if budget.get("within_budget", True):
        return None
    used = {r["id"] for r in budget["route"]}
    got = kb.recommend(month, inp["budget_vnd"], budget["days"], budget["people"], inp.get("origin"),
                       (kb.get_destination(budget["route"][0]["id"]).get("tags") or [])[:3], limit=6)
    return [{"name": x["name"], "cost_vnd": x["cost_vnd"] * budget["people"], "style_vi": x["style_vi"]}
            for x in got if x["id"] not in used and not x["over_budget"]][:3]


def cap_recommend(inp, ctx):
    month = int(inp.get("month") or datetime.now().month)
    if inp.get("list_all"):
        return "ok", {"month": month, "provinces": kb.all_provinces(month, inp.get("origin"))}, \
            [config.AGENT_ID + "/knowledge"]
    out = {"month": month, "suggestions": _recommend(inp, month),
           **{k: inp[k] for k in ("budget_vnd", "days", "people", "tags", "region", "climate") if inp.get(k)}}
    return "ok", out, [config.AGENT_ID + "/knowledge"]


def cap_share_knowledge(inp, ctx):
    """Agent khác dạy cho Travel Agent: {key, content, confidence, version, ttl}."""
    if not inp.get("key") or "content" not in inp:
        return "error", {"error": "cần key và content"}, []
    item, result = memory.put(inp["key"], inp["content"], source_agent=ctx.requester or "unknown",
                              confidence=float(inp.get("confidence", 0.5)),
                              ttl=inp.get("ttl"), version=int(inp.get("version", 1)),
                              lamport=inp.get("lamport", ctx.lamport))
    return "ok", {"result": result, "item": item}, [ctx.requester or "unknown"]


SLOT_QUESTIONS = {
    "destination": "Bạn muốn đi đâu (biển, núi, phố cổ...) hay để mình gợi ý?",
    "days": "Chuyến đi khoảng mấy ngày?",
    "month": "Bạn dự định đi vào tháng nào?",
    "budget_vnd": "Ngân sách khoảng bao nhiêu cho cả chuyến?",
    "people": "Đi mấy người, có trẻ nhỏ hay người lớn tuổi không?",
}


# Câu hỏi cần thông tin cụ thể (đi lại, ăn ở, vé, mẹo...) -> trả lời từ tài liệu thay vì tóm tắt chung
QA_Q = re.compile(r"quan an|quan ca phe|quan nao|quan ngon|nha hang|khach san|homestay|nha nghi|\bo dau\b|"
                  r"o khu nao|nen o\b|di bang|bang gi\b|bang cach nao|phuong tien|di lai|di chuyen|tau hoa|\btau\b|xe khach|xe buyt|may bay|san bay|"
                  r"gia ve|mua ve|ve vao|ve tham quan|mo cua|may gio|cho dem|cho noi|mua gi|mua sam|dac san|"
                  r"an gi|mon gi|uong gi|ca phe|cafe|le hoi|an toan|luu y|kinh nghiem|trekking|leo nui|"
                  r"tam bien|lan bien|cap treo|bao tang|ngoi chua|chua nao|lang nghe|ban lang|thue xe|xe may|"
                  r"\bgrab\b|taxi|lich su|van hoa|co gi hay|choi gi|lam gi|lang tam|\bthac\b|nen di dau|dia diem|"
                  r"diem tham quan|\bnao dep\b|bai bien nao|nui nao|dao nao")
LICH_Q = re.compile(r"lich trinh|len lich|ke hoach|\bngay\b|\bdem\b|chi phi|ngan sach|du tinh|het bao nhieu")


def _kb_passage(dest, origin=None):
    """Một đoạn viết từ dữ liệu có cấu trúc của nhóm, để nơi nào cũng trả lời được dù tài liệu mở còn thiếu."""
    p = kb.province_of(dest)
    where = p["name"] + (" - tỉnh mới từ 1/7/2025, gồm cả %s cũ" % ", ".join(p["merged_from"]) if p["merged_from"] else "")
    txt = ["%s (thuộc %s). %s" % (dest["name"], where, dest["climate"]),
           "Món ngon: %s." % ", ".join(dest["foods"]),
           "Điểm tham quan: %s." % ", ".join(
               a["name"] + (" (vé khoảng %s)" % _vnd(a["ticket_vnd"]) if a.get("ticket_vnd") else "")
               for a in dest["attractions"])]
    for label, key in (("Đi lại", "getting_around"), ("Lưu ý", "tips")):
        if dest.get(key):
            txt.append("%s: %s" % (label, dest[key]))
    org = origin if origin and origin["id"] != dest["id"] else kb.default_origin(dest)
    ways = [w for w in kb.pricing.transport_options(org, dest, 2) if w["mode"] != "limousine"]
    txt.append("Cách đi từ %s: %s." % (org["name"], "; ".join(
        "%s khoảng %s giờ một chiều, khứ hồi khoảng %s - %s một người" % (
            w["label"], ("%g" % w["hours"]).replace(".", ","), _vnd(w["low"]), _vnd(w["high"])) for w in ways)))
    go = kb.cost_example(dest)
    txt.append("Chi phí ví dụ %d ngày, %d người đi từ %s: khoảng %s đến %s." % (
        go["days"], go["people"], go["origin_name"], _vnd(go["low_vnd"]), _vnd(go["high_vnd"])))
    return {"dest_name": dest["name"], "section": "điểm đến trong kho dữ liệu nhóm 09 (giá là ước tính)", "title": dest["name"],
            "url": "", "source": "knowledge", "text": " ".join(txt)}


def cap_travel_qa(inp, ctx):
    """Hỏi đáp mở từ tài liệu (RAG): tìm đoạn liên quan rồi để LLM trả lời có trích nguồn [n]."""
    question = (inp.get("question") or inp.get("_text") or "").strip()
    dest_id = None
    if inp.get("destination"):
        d = kb.get_destination(inp["destination"])
        dest_id = d["id"] if d else retrieval.find_destination(str(inp["destination"]))
    dest_id = dest_id or retrieval.find_destination(question)
    if not question:
        return "error", {"error": "cần question"}, []
    if not retrieval.available():
        return "error", {"error": "chưa dựng chỉ mục tài liệu (rag/build_index.py)"}, []
    hits = retrieval.search(question, dest_id, k=5, trace_id=ctx.trace_id)
    passages = [{k: h[k] for k in ("dest_name", "section", "title", "url", "source", "text")} for h in hits]
    in_kb = bool(dest_id and kb.get_destination(dest_id))
    if in_kb:
        # Câu hỏi theo tên tỉnh ("Đồng Tháp có món gì ngon") -> kèm cả nơi khác cùng tỉnh
        here = kb.get_destination(dest_id)
        same = [here] + (kb.siblings(here) if kb.find_places(question)[2] else [])
        passages += [_kb_passage(d, kb.find_places(question)[0]) for d in same[:3]]
    out = {"question": question, "destination": dest_id, "in_kb": in_kb, "passages": passages,
           "dest_name": passages[0]["dest_name"] if passages else (dest_id or "")}
    sources = [config.AGENT_ID + "/rag"] + list(dict.fromkeys(p["url"] or config.AGENT_ID + "/knowledge"
                                                              for p in passages))
    return ("ok" if passages else "no_docs"), out, sources


def _src_label(p):
    site = {"vi.wikivoyage": "Wikivoyage (vi)", "en.wikivoyage": "Wikivoyage (en)",
            "vi.wikipedia": "Wikipedia (vi)", "knowledge": p["dest_name"]}.get(p["source"], p["source"])
    return "%s — %s" % (site, p["section"] or p["title"])


def _qa_sources(out):
    if not out.get("passages"):
        return []
    docs = ["[%d] %s %s" % (i, _src_label(p), p["url"]) for i, p in enumerate(out["passages"], 1) if p["url"]]
    own = ["[%d] %s" % (i, _src_label(p)) for i, p in enumerate(out["passages"], 1) if not p["url"]]
    return (["Nguồn tài liệu (CC BY-SA 4.0): " + "; ".join(docs)] if docs else []) + (
        ["Nguồn dữ liệu của nhóm: " + "; ".join(own)] if own else [])


def cap_clarify(inp, ctx):
    """Yêu cầu quá mơ hồ -> hỏi lại các thông tin còn thiếu thay vì đoán."""
    missing = [k for k in ("destination", "days", "month", "budget_vnd", "people") if not inp.get(k)]
    out = {"missing": missing, "questions": [SLOT_QUESTIONS[k] for k in missing[:3]],
           "known": {k: v for k, v in inp.items() if k in SLOT_QUESTIONS and v}}
    month = inp.get("month") or datetime.now().month
    out["suggestions"] = _recommend(inp, month, 3)
    out["month"] = month
    return "need_info", out, [config.AGENT_ID + "/knowledge"]


def cap_out_of_scope(inp, ctx):
    return "out_of_scope", {"message": "Mình là trợ lý du lịch Việt Nam, chỉ hỗ trợ lịch trình, điểm đến, "
                                       "chi phí và gợi ý chuyến đi.",
                            "supported": config.CAPABILITIES}, []


def cap_unknown_place(inp, ctx):
    """Địa danh chưa có trong knowledge -> nói thật + gợi ý nơi có dữ liệu, không bịa."""
    month = inp.get("month") or datetime.now().month
    return "unsupported_destination", {
        "place": inp.get("other_place"), "month": month,
        "supported_destinations": [d["name"] for d in kb.DESTINATIONS],
        "suggestions": _recommend(inp, month, 3)}, \
        [config.AGENT_ID + "/knowledge"]


CAPS = {
    "travel_plan": cap_travel_plan,
    "destination_info": cap_destination_info,
    "travel_budget_estimate": cap_budget,
    "recommend_destination": cap_recommend,
    "share_knowledge": cap_share_knowledge,
    "clarify": cap_clarify,
    "out_of_scope": cap_out_of_scope,
    "unknown_place": cap_unknown_place,
    "travel_qa": cap_travel_qa,
}
NEEDS_DESTINATION = ("travel_plan", "travel_budget_estimate", "destination_info")


# ------------------------------------------------------------------ trả lời bằng lời
def _months(m):
    return ", ".join(str(x) for x in m) if isinstance(m, (list, tuple)) else str(m)


def _vnd(x):
    return "{:,}".format(int(x)).replace(",", ".") + "đ"


def _hours(h):
    """4.3 -> '4,5 giờ' (làm tròn nửa giờ)."""
    h = max(0.5, round(h * 2) / 2)
    return ("%g" % h).replace(".", ",") + " giờ"


def _budget_lines(b):
    """Diễn giải chi phí: tổng, khoảng dao động, từng khoản, vé theo nơi xuất phát, các mức khác."""
    lo, hi = b["range_vnd"]
    lines = ["Chi phí mức %s: ~%s cho %d người, %d ngày (dao động từ %s đến %s tùy lúc đặt; khoảng %s/người)." % (
        b["style_vi"], _vnd(b["total_vnd"]), b["people"], b["days"], _vnd(lo), _vnd(hi), _vnd(b["per_person_vnd"]))]
    p = b["breakdown_vnd"]
    parts = []
    if p["transport"] and len(b["route"]) > 1:
        go, back = b["transport"], b["transport_back"]
        home = ("ở %s luôn" % b["route"][-1]["name"] if back["mode"] == "local" else
                "về %s, khoảng %s" % (back["label"], _hours(back["hours"])))
        parts.append("vé đường dài cả tuyến từ %s %s (đi %s, khoảng %s; %s; gồm cả %d lần chuyển chặng)" % (
            b["origin_name"], _vnd(p["transport"]), go["label"], _hours(go["hours"]), home, len(b["route"]) - 1))
    elif p["transport"]:
        parts.append("vé đi về từ %s %s (%s, khoảng %s mỗi chiều)" % (
            b["origin_name"], _vnd(p["transport"]), b["transport"]["label"], _hours(b["transport"]["hours"])))
    if p["room"]:
        parts.append("phòng %d đêm %s (%s)" % (b["nights"], _vnd(p["room"]), b["stay"]))
    parts += ["ăn uống %s" % _vnd(p["food"]), "đi lại tại chỗ %s" % _vnd(p["local"])]
    if p["tickets"]:
        parts.append("vé tham quan %s" % _vnd(p["tickets"]))
    parts.append("dự phòng %s" % _vnd(p["reserve"]))
    lines.append("Gồm: %s." % "; ".join(parts))
    alt = b.get("alt_origin")
    if alt:
        lines.append("Bạn chưa nói đi từ đâu nên mình tạm tính từ %s; nếu đi từ %s thì tổng khoảng %s (%s)." % (
            b["origin_name"], alt["origin_name"], _vnd(alt["total_vnd"]), alt["label"]))
    others = ["%s %s" % (kb.STYLE_VI[k], _vnd(v)) for k, v in b["all_styles_vnd"].items() if k != b["style"]]
    if others:
        lines.append("Các mức khác: %s." % ", ".join(others))
    if b.get("style_note"):
        lines.append("Lưu ý: %s." % b["style_note"])
    if "within_budget" in b:
        txt = "So với ngân sách %s: %s." % (_vnd(b["budget_vnd"]), "vừa đủ (còn dư %s)" % _vnd(b["remaining_vnd"])
                                            if b["within_budget"] else "VƯỢT %s" % _vnd(-b["remaining_vnd"]))
        fit = b.get("fit_days")
        if fit:
            txt += " Muốn vừa ngân sách thì rút còn %d ngày: khoảng %s." % (fit["days"], _vnd(fit["total_vnd"]))
        if b.get("alternatives"):
            txt += " Cùng số ngày và số tiền này có thể đi: %s." % ", ".join(
                "%s (~%s cả nhóm, mức %s)" % (x["name"], _vnd(x["cost_vnd"]), x["style_vi"]) for x in b["alternatives"])
        lines.append(txt)
    return lines


def _province_line(p, name):
    if not p or not (p.get("other_destinations") or p.get("merged_from")):
        return None
    txt = "%s hiện thuộc %s" % (name, p["name"]) if p["name"] not in name else p["name"]
    if p["merged_from"]:
        txt += " (tỉnh mới, gộp cả %s)" % ", ".join(p["merged_from"])
    if p["other_destinations"]:
        txt += "; cùng tỉnh còn có: %s" % ", ".join(p["other_destinations"])
    return txt + "."


def _suggestion_lines(out):
    """Danh sách gợi ý: nơi, tỉnh, số ngày, chi phí nhiều mức, cách đi, lý do."""
    s = out["suggestions"]
    if not s:
        return ["Chưa tìm được nơi nào khớp yêu cầu, bạn thử nới số ngày hoặc ngân sách nhé."]
    cond = ["tháng %d" % out["month"]]
    if out.get("region"):
        cond.append("vùng %s" % out["region"])
    if out.get("tags"):
        cond.append("sở thích: %s" % ", ".join(out["tags"]))
    if out.get("days"):
        cond.append("%d ngày" % out["days"])
    if out.get("budget_vnd"):
        cond.append("ngân sách %s" % _vnd(out["budget_vnd"]) + (
            " cho %d người (%s/người)" % (out["people"], _vnd(out["budget_vnd"] // out["people"]))
            if (out.get("people") or 1) > 1 else "/người"))
    lines = ["Gợi ý %d nơi cho %s (giá mỗi người, tính đi từ %s, đã gồm vé đi về):" % (
        len(s), "; ".join(cond), s[0]["origin_name"])]
    for i, x in enumerate(s, 1):
        lo, _, hi = x["suggested_days"]
        where = "" if not x["province"] or x["province"] == x["name"] else " (%s)" % x["province"]
        cost = "%s mức %s" % (_vnd(x["cost_vnd"]), x["style_vi"])
        if x["min_cost_vnd"] != x["cost_vnd"]:
            cost += ", rẻ nhất khoảng %s" % _vnd(x["min_cost_vnd"])
        if x["over_budget"]:
            cost += " (VƯỢT ngân sách)"
        txt = "%d. %s%s: %d ngày, ~%s; %s, khoảng %s mỗi chiều; hợp đi %s ngày. %s Nổi bật: %s." % (
            i, x["name"], where, x["days"], cost, x["transport"], _hours(x["transport_hours"]),
            lo if lo == hi else "%d đến %d" % (lo, hi), x["reason"], ", ".join(x["highlights"]))
        if x.get("event"):
            txt += " Dịp này: %s." % x["event"]
        lines.append(txt)
    return lines


def _short(suggestions):
    return ", ".join("%s (từ %s/người)" % (x["name"], _vnd(x["min_cost_vnd"])) for x in suggestions)


def render_text(capability, status, out):
    if status == "error":
        return "Xin lỗi: %s." % out.get("error")
    if capability == "travel_plan":
        b = out["budget"]
        lines = ["Lịch trình %d ngày ở %s (tháng %d, %d người) - %s" % (
            out["days"], out["destination"], out["month"], out["people"], out["month_assessment"])]
        if len(out.get("route") or []) > 1:
            lines.append("%s: %s." % (
                "Tuyến %s" % out["tour"] if out.get("tour") else "Đi nhiều nơi" if out.get("stops_asked")
                else "%s chơi trong %d ngày là đủ, nên phần còn lại ghép thêm nơi gần đó" % (
                    out["route"][0]["name"], out["route"][0]["days"]),
                ", ".join("%s %d ngày" % (r["name"], r["days"]) for r in out["route"])))
        if out.get("days_asked", 0) > out["days"]:
            lines.append("Mỗi lịch trình tối đa %d ngày, nên đây là %d ngày đầu của chuyến %d ngày." % (
                kb.MAX_DAYS, out["days"], out["days_asked"]))
        stop = None
        for d in out["itinerary"]:
            if len(out.get("route") or []) > 1 and d.get("stop") != stop:
                stop = d["stop"]
                lines.append(" %s:" % stop)
            parts = []
            for x in d.get("schedule") or [{"slot": None, "name": n} for n in d["activities"]]:
                txt = ("%s: " % kb.SLOT_VI[x["slot"]] if x.get("slot") else "") + x["name"]
                if x.get("includes"):
                    txt += " (gồm %s)" % ", ".join(x["includes"])
                parts.append(txt)
            area = (" [khu %s]" % d["area"]) if d.get("area") else ""
            lines.append("  Ngày %d%s: %s; ăn: %s%s" % (d["day"], area, "; ".join(parts) or "tự do",
                                                      d["food"], (" (%s)" % d["note"]) if d.get("note") else ""))
        jump = out.get("max_jump_km", 0)
        how = ("mỗi ngày gom các điểm gần nhau (xa nhất %.1f km giữa 2 điểm liên tiếp)" % jump if jump
               else "mỗi ngày tập trung một khu, không phải di chuyển xa")
        if any(s.get("slot") == "evening" for d in out["itinerary"] for s in d.get("schedule") or []):
            how += ", tối dành cho hoạt động về đêm"
        lines.append("Cách sắp xếp: %s." % how)
        c = out.get("context") or {}
        if c.get("vibe"):
            lines.append("Không khí: %s" % c["vibe"])
        if c.get("event"):
            lines.append("Tháng %d: %s." % (out["month"], c["event"]))
        if c.get("crowded"):
            lines.append("Đây là tháng cao điểm, nên đặt phòng sớm.")
        lines += _budget_lines(b)
        if out.get("province"):
            lines.append(_province_line(out["province"], out["destination"]))
            lines = [x for x in lines if x]
        lines += _weather_lines(out)
        lines += _news_lines(out)
        lines += _food_lines(out)
        return "\n".join(lines)
    if status == "need_info":
        lines = ["Để lên kế hoạch sát nhu cầu, mình cần thêm vài thông tin:"]
        lines += ["- " + q for q in out["questions"]]
        if out.get("suggestions"):
            lines.append("Nếu chưa chọn được nơi, tháng %d bạn có thể cân nhắc: %s." % (
                out["month"], _short(out["suggestions"])))
        return "\n".join(lines)
    if status == "out_of_scope":
        return out["message"] + " Bạn đang định đi đâu chơi không?"
    if status == "unsupported_destination":
        return ("Hiện mình chưa có dữ liệu đáng tin về %s nên không muốn đoán giá hay lịch trình. "
                "Mình đang có dữ liệu chi tiết cho %d điểm đến ở đủ 34 tỉnh thành Việt Nam. Tháng %d gợi ý: %s." % (
                    out.get("place") or "nơi này", len(out["supported_destinations"]), out["month"],
                    _short(out["suggestions"])))
    if capability == "travel_budget_estimate":
        head = "Ước tính chuyến %s %d ngày cho %d người%s." % (
            out["destination"], out["days"], out["people"], ", tháng %d" % out["month"] if out.get("month") else "")
        if len(out["route"]) > 1:
            head += " Lộ trình: %s." % ", ".join("%s %d ngày" % (r["name"], r["days"]) for r in out["route"])
        return "\n".join([head] + _budget_lines(out))
    if capability == "recommend_destination" and out.get("provinces"):
        rows = out["provinces"]
        base = Counter(r["origin_name"] for r in rows).most_common(1)[0][0]
        lines = ["Gợi ý cho đủ %d tỉnh thành (giá mỗi người khi đi 2 người từ %s, gồm vé đi về, từ mức rẻ nhất đến cao "
                 "nhất; dấu * là đang đúng mùa đẹp tháng %d):" % (len(rows), base, out["month"])]
        for i, r in enumerate(rows, 1):
            lo, _, hi = r["days"]
            lines.append("%d. %s: %s%s, %s ngày, %s - %s%s" % (
                i, r["province"], r["destination"], "*" if r["good_now"] else "", lo if lo == hi else "%d-%d" % (lo, hi),
                _vnd(r["low_vnd"]), _vnd(r["high_vnd"]),
                (" (đi từ %s)" % r["origin_name"] if r["origin_name"] != base else "")
                + ("; còn có %s" % ", ".join(r["others"]) if r["others"] else "")))
        return "\n".join(lines)
    if capability == "recommend_destination":
        return "\n".join(_suggestion_lines(out))
    if capability == "travel_qa":
        if not out.get("passages"):
            return "Mình chưa tìm thấy thông tin về câu hỏi này trong tài liệu du lịch đang có."
        lines = ["Các đoạn tài liệu liên quan tới %s:" % (out.get("dest_name") or "câu hỏi")]
        for i, p in enumerate(out["passages"], 1):
            lines.append("[%d] %s — %s:\n%s" % (i, p["dest_name"], p["section"] or p["title"], p["text"]))
        if out.get("destination") and not out.get("in_kb"):
            lines.append("Lưu ý: nhóm chưa có dữ liệu chi phí và lịch trình chi tiết cho %s, chỉ có tài liệu "
                         "tham khảo." % out.get("dest_name"))
        return "\n".join(lines)
    if capability == "destination_info" and out.get("weather"):
        lines = _weather_lines(out)
        lines[0] = "%s - %s" % (out["name"], lines[0])
        lines.append("Khí hậu chung: %s Nên đi tháng %s." % (out["climate"], _months(out["best_months"])))
        return "\n".join(lines)
    if capability == "destination_info":
        txt = "%s (%s). Thời tiết: %s Nên đi tháng %s. Điểm nổi bật: %s. Món ngon: %s." % (
            out["name"], out.get("subregion") or out["region"], out["climate"], _months(out["best_months"]),
            ", ".join(out["attractions"][:4]), ", ".join(out["foods"]))
        if out.get("vibe"):
            txt += " Không khí: %s" % out["vibe"]
        if out.get("month_assessment"):
            txt += " " + out["month_assessment"]
        if out.get("event"):
            txt += " Dịp này: %s." % out["event"]
        c = out.get("cost_example")
        if c:
            lo, _, hi = out["suggested_days"]
            txt += " Nên đi %s ngày. Ví dụ %d ngày cho %d người đi từ %s: khoảng %s (%s) đến %s (%s)." % (
                lo if lo == hi else "%d đến %d" % (lo, hi), c["days"], c["people"], c["origin_name"], _vnd(c["low_vnd"]),
                c["low_style"], _vnd(c["high_vnd"]), c["high_style"])
        more = _province_line(out.get("province"), out["name"])
        if more:
            txt += " " + more
        return txt
    return json.dumps(out, ensure_ascii=False)


def understand(text, deadline=None):
    """Đọc hiểu câu hỏi: Gemini -> Qwen local -> luật. Trả (intent, tham số, intent theo luật, nguồn)."""
    rule_cap, rule_extra = kb.parse_text(text or "")
    # Bên gọi có deadline: đọc hiểu chỉ được dùng tối đa 1/3 thời gian còn lại
    got = llm.understand_gemini(text, (deadline - time.time()) / 3 if deadline else None) if text else None
    if got:
        cap, slots = kb.merge_gemini(got[0], got[1], rule_extra)
        return cap, slots, (cap if cap in NEEDS_DESTINATION or not slots.get("destination") else rule_cap), "gemini"
    parsed = llm.extract_intent(kb.nlu_text(text), kb.NLU_IDS) if text else None
    cap, slots = kb.ground_llm_slots(text, *parsed) if parsed else (rule_cap, dict(rule_extra))
    return cap, kb.merge_slots(text or "", slots, rule_extra), rule_cap, "llm" if parsed else "rules"


# ------------------------------------------------------------------ entry point
def handle_request(payload, ctx):
    """payload: {"capability": ..., "input": {...}}  hoặc  {"text": "câu hỏi tự do"}.
    Trả về payload response theo common contract: agent_id, capability, status, output."""
    t0 = time.time()
    raw_inp = payload.get("input")
    text = (payload.get("text") or payload.get("query") or payload.get("question")
            or payload.get("message") or (raw_inp if isinstance(raw_inp, str) else None))
    capability = payload.get("capability")
    inp = dict(raw_inp) if isinstance(raw_inp, dict) else {}
    nlu = None
    if capability not in CAPS:
        if capability and not text:
            return {"agent_id": config.AGENT_ID, "capability": capability, "status": "error",
                    "error": "capability không hỗ trợ", "supported": config.CAPABILITIES}
        capability, extra, rule_cap, nlu = understand(text, ctx.deadline)
        extra.update(inp)
        inp = extra
        if inp.get("destination") and capability in ("out_of_scope", "recommend_destination", "clarify"):
            capability = rule_cap                 # câu có nêu nơi đến cụ thể: theo luật từ khóa
        elif not inp.get("destination") and (inp.get("list_all") or (capability in ("clarify", "out_of_scope") and any(
                inp.get(k) for k in ("tags", "region", "climate", "origin")) and rule_cap == "recommend_destination")):
            capability = "recommend_destination"
        if inp.get("foreign") and not inp.get("destination"):
            capability, inp["other_place"] = "unknown_place", inp["foreign"]
        if capability in NEEDS_DESTINATION and not inp.get("destination"):
            if inp.get("other_place"):
                capability = "unknown_place"
            elif any(inp.get(k) for k in ("month", "budget_vnd", "tags", "region", "climate", "origin")):
                capability = "recommend_destination"     # có ràng buộc -> gợi ý nơi phù hợp
            else:
                capability = "clarify"
        elif capability == "recommend_destination" and inp.get("other_place") and not inp.get("month"):
            capability = "unknown_place"
        if (inp.get("destination") and capability in ("destination_info", "clarify")
                and WEATHER_Q.search(kb.norm(text or ""))):
            capability, inp["ask_weather"] = "destination_info", True
        elif retrieval.available() and text:
            mentioned = retrieval.find_destinations(text)
            rag_only = [d for d in mentioned if not kb.get_destination(d)]
            rag_dest = retrieval.find_destination(text)
            if rag_only and capability not in ("out_of_scope", "share_knowledge"):
                # Nơi chưa có trong kho dữ liệu nhưng có tài liệu -> trả lời từ tài liệu (nói rõ thiếu chi phí)
                capability, inp["destination"] = "travel_qa", rag_only[-1]
            elif (capability in ("destination_info", "clarify") and (inp.get("destination") or rag_dest)
                  and QA_Q.search(kb.norm(text))):
                capability = "travel_qa"
            elif (capability == "travel_plan" and inp.get("destination") and QA_Q.search(kb.norm(text))
                  and not any(inp.get(k) for k in ("days", "people", "budget_vnd"))
                  and not LICH_Q.search(kb.norm(text))):
                capability = "travel_qa"                   # "đi Sa Pa bằng tàu thế nào": hỏi đáp, không phải lịch trình
        if capability == "travel_qa":
            inp.setdefault("_text", text)
    elif capability == "travel_qa" and text and not inp.get("question"):
        inp["question"] = text

    status, output, sources = CAPS[capability](inp, ctx)
    answer, writer = None, None
    if capability != "share_knowledge":
        draft = render_text(capability, status, output)
        question = text or inp.get("question")
        guide = (llm.write_answer(question, draft, budget_s=ctx.budget(config.ANSWER_BUDGET_S),
                                  mode="qa" if capability == "travel_qa" else "guide")
                 if question and status not in ("error", "out_of_scope", "no_docs")
                 and not output.get("provinces") else None)     # bảng 34 tỉnh: trả nguyên văn, không cần LLM
        answer, writer = guide or draft, llm.used_model() if guide else "template"
        if guide and capability == "travel_plan":
            # Câu văn HDV do LLM viết; dữ liệu thời gian thực + nguồn luôn in nguyên văn, không qua LLM.
            facts = _weather_lines(output) + _news_lines(output) + _food_lines(output)
            facts.append("Nguồn: %s." % ", ".join(sources))
            answer = guide + "\n\n— Dữ liệu thời gian thực —\n" + "\n".join(facts)
        elif capability == "travel_qa" and status == "ok":
            if guide:
                answer = guide + "\n\n— " + "\n".join(_qa_sources(output))
            else:                                  # không viết được -> trả đoạn trích nguyên văn + nguồn
                answer = draft + "\n\n— " + "\n".join(_qa_sources(output))
        elif guide and capability == "destination_info" and output.get("weather"):
            facts = _weather_lines(output) + ["Nguồn: %s." % ", ".join(sources)]
            answer = guide + "\n\n— Dữ liệu thời gian thực —\n" + "\n".join(facts)
    log_event("request.done", capability=capability, status=status, nlu=nlu,
              latency_ms=int((time.time() - t0) * 1000), trace_id=ctx.trace_id)
    return {"agent_id": config.AGENT_ID, "capability": capability, "status": status,
            "input": inp, "output": output, "answer": answer, "sources": sources,
            "kb_version": kb.KB_VERSION, "llm": {"nlu": config.NLU_MODEL if nlu == "gemini" else llm.active_model() if nlu == "llm" else nlu, "answer": writer}}
