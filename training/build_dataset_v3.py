"""Dataset v3: model VIẾT CÂU TRẢ LỜI trung thực (writer) cho Travel Agent.

Khác v2:
  * Bản nháp sinh bằng planner HIỆN TẠI với nguồn giả lập đúng định dạng thật (dự báo Open-Meteo theo ngày,
    agent thời tiết nhóm khác, khí hậu, memory stale, tin RSS, Food agent) + câu hỏi thời tiết.
  * Nhãn tốt/xấu do GUARD (llm.guard_check) chấm tự động, không chấm tay:
      chosen   = câu trả lời qua guard + đủ ngày (ưu tiên model thầy qwen2.5:7b, có thể sau 1 lần góp ý)
      rejected = câu trả lời THẬT bị guard bắt (ưu tiên của chính model học trò qwen2.5:3b -> on-policy);
                 không có thì làm hỏng có chủ đích theo các lỗi hay gặp (thêm giờ/nhiệt độ, bịa thời tiết,
                 tự viết lịch theo ngày, đổi giá, nói dối ngân sách, lẫn tiếng Anh).
  * TEST_HARD (seeds_v2) và WEATHER_TEST dưới đây KHÔNG dùng để train (assert) -> dùng cho eval_v3.py.

Chạy:  python training/build_dataset_v3.py      (cần Ollama có qwen2.5:7b và qwen2.5:3b; kết quả được cache)
       LIMIT=10 python training/build_dataset_v3.py   (chạy thử 10 câu)
"""

import json
import os
import random
import re
import sys
import threading
import time
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from datetime import date, timedelta

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path[:0] = [ROOT, HERE]
os.environ.setdefault("LLM_BACKEND", "none")

import external               # noqa: E402
import knowledge as kb        # noqa: E402
import llm                    # noqa: E402
import planner                # noqa: E402
from seeds_v2 import SEEDS, TEST_HARD   # noqa: E402
from paraphrases_claude import PARA     # noqa: E402

OUT_DIR = os.path.join(HERE, "data_v3")
os.makedirs(OUT_DIR, exist_ok=True)
CACHE = os.path.join(OUT_DIR, os.environ.get("CACHE_FILE", "gen_cache.jsonl"))
TEACHER = os.environ.get("TEACHER_MODEL", "qwen2.5:7b")
STUDENT = os.environ.get("STUDENT_MODEL", "qwen2.5:3b")
OLLAMA = "http://127.0.0.1:11434/api/chat"

# Câu hỏi thời tiết viết tay (agent đổi sang destination_info + dự báo thật).
WEATHER_SEEDS = [
    ("thời tiết Đà Lạt mấy hôm nay thế nào", "da_lat"), ("Sa Pa tuần này có lạnh không", "sa_pa"),
    ("du bao thoi tiet ha long 3 ngay toi", "ha_long"), ("Hội An tuần này có mưa không bạn", "hoi_an"),
    ("thời tiết Phú Quốc cuối tuần này sao, đi biển được không", "phu_quoc"),
    ("Nha Trang mấy ngày tới trời mưa không", "nha_trang"), ("Huế dạo này mưa nhiều không", "hue"),
    ("thời tiết Hà Nội 3 hôm tới", "ha_noi"), ("Đà Nẵng tuần này nắng không, tính đi tắm biển", "da_nang"),
    ("Sài Gòn mấy hôm nay nóng không", "ho_chi_minh"), ("ê thời tiết đà lạt tuần này lạnh k", "da_lat"),
    ("cho mình hỏi nhiệt độ Sa Pa mấy ngày tới", "sa_pa"), ("halong tuan nay co mua khong", "ha_long"),
    ("dự báo thời tiết Hội An 5 ngày tới", "hoi_an"), ("Phú Quốc mấy hôm tới có mưa không ạ", "phu_quoc"),
    ("thoi tiet nha trang tuan nay", "nha_trang"), ("Huế mấy ngày tới trời thế nào", "hue"),
    ("Hà Nội tuần này có lạnh không bạn ơi", "ha_noi"), ("da nang 3 ngay toi troi mua khong", "da_nang"),
    ("thời tiết TP.HCM tuần này", "ho_chi_minh"), ("Mai mình lên Đà Lạt, dự báo thời tiết sao", "da_lat"),
    ("Sa Pa có tuyết không, thời tiết mấy hôm tới", "sa_pa"),
    ("Cuối tuần đi Hạ Long thời tiết có ổn để đi du thuyền không", "ha_long"),
    ("Hội An mấy ngày tới có nắng không để chụp ảnh", "hoi_an"),
    ("thời tiết phú quốc 3 ngày tới thế nào ad", "phu_quoc"),
    ("Nha Trang tuần này có nắng đẹp không", "nha_trang"),
]
WEATHER_TEST = [
    ("thời tiết Huế cuối tuần này có mưa không", "hue"), ("dalat may hom nay nhiet do bao nhieu", "da_lat"),
    ("Sa Pa tuần này có rét đậm không bạn", "sa_pa"), ("Hạ Long mấy ngày tới thời tiết sao", "ha_long"),
    ("Phú Quốc tuần này đi lặn được không, có mưa không", "phu_quoc"),
    ("thời tiết đà nẵng 2 ngày tới", "da_nang"), ("Hà Nội mấy hôm tới có mưa không", "ha_noi"),
    ("Nha Trang cuối tuần thời tiết thế nào", "nha_trang"),
]
_seed_norm = {kb.norm(t) for t, _ in SEEDS} | {kb.norm(t) for t, _ in WEATHER_SEEDS}
assert not (_seed_norm & {kb.norm(t) for t, _ in TEST_HARD}), "TEST_HARD bị lẫn vào train"
assert not (_seed_norm & {kb.norm(t) for t, _ in WEATHER_TEST}), "WEATHER_TEST bị lẫn vào train"


# ------------------------------------------------------------------ Ollama + cache
_cache, _lock = {}, threading.Lock()
for _f in sorted(os.listdir(OUT_DIR)):            # đọc mọi file cache (có thể sinh song song nhiều tiến trình)
    if _f.startswith("gen_cache") and _f.endswith(".jsonl"):
        for line in open(os.path.join(OUT_DIR, _f), encoding="utf-8"):
            try:
                r = json.loads(line)
            except ValueError:
                continue
            _cache[r["key"]] = r["out"]


def gen(model, key, messages, temperature, max_tokens=1000):
    k = "%s|%s" % (model, key)
    if k in _cache:
        return _cache[k]
    body = {"model": model, "messages": messages, "stream": False,
            "options": {"temperature": temperature, "num_predict": max_tokens, "num_ctx": 4096}}
    req = urllib.request.Request(OLLAMA, data=json.dumps(body).encode(), headers={"Content-Type": "application/json"})
    out, secs = None, 0
    for attempt in range(3):
        try:
            t0 = time.time()
            with urllib.request.urlopen(req, timeout=300) as resp:
                out = json.loads(resp.read())["message"]["content"].strip()
            secs = time.time() - t0
            break
        except Exception as err:
            print("  retry", model, attempt, err, flush=True)
            time.sleep(3)
    if out is None:
        return None
    with _lock:
        _cache[k] = out
        with open(CACHE, "a", encoding="utf-8") as f:
            f.write(json.dumps({"key": k, "out": out, "secs": round(secs, 1)}, ensure_ascii=False) + "\n")
    return out


# ------------------------------------------------------------------ nguồn giả lập đúng định dạng thật
TMAX = {"ha_noi": 21, "sa_pa": 13, "ha_long": 22, "hue": 24, "da_nang": 26, "hoi_an": 26, "da_lat": 22,
        "nha_trang": 28, "phu_quoc": 31, "ho_chi_minh": 32}
DRY = [0, 1, 2, 3]
WET = [51, 53, 61, 63, 80, 81, 95]
NEWS_TPL = ["%s đón lượng khách tăng mạnh dịp cuối năm", "%s thí điểm phố đi bộ cuối tuần",
            "Giá phòng khách sạn ở %s tăng dịp lễ", "%s tổ chức lễ hội ẩm thực đường phố",
            "Mở thêm đường bay thẳng tới %s", "%s ra mắt tour đêm cho du khách"]


def sim_daily(dest, rng, wet_ratio):
    start = date.today()
    days = []
    for i in range(7):
        wet = rng.random() < wet_ratio
        code = rng.choice(WET if wet else DRY)
        tmax = TMAX[dest["id"]] + rng.randint(-3, 3)
        rain = round(rng.uniform(2, 25), 1) if wet else round(rng.choice([0, 0, 0.2, 0.8]), 1)
        prob = rng.randint(55, 98) if wet else rng.randint(3, 40)
        days.append({"date": (start + timedelta(days=i)).isoformat(), "desc": external.WMO_VI[code],
                     "tmin": tmax - rng.randint(5, 9), "tmax": tmax, "rain_mm": rain, "rain_prob": prob,
                     "rainy": rain >= 5 or (rain >= 2.5 and prob >= 70)})
    rd = sum(1 for x in days if x["rainy"])
    return {"provider": "open-meteo", "daily": days, "rainy_days": rd, "rainy": rd * 2 > len(days)}


def sim_weather(dest, rng, month):
    if month and month != date.today().month:
        return {"status": "climate", "source": "team_09_travel/knowledge",
                "data": {"climate": dest["climate"], "assessment": kb.month_assessment(dest, month)}}
    r = rng.random()
    wet_ratio = rng.choice([0.1, 0.3, 0.6, 0.85])
    if r < 0.45:
        return {"status": "ok", "source": "open-meteo", "data": sim_daily(dest, rng, wet_ratio)}
    if r < 0.6:
        return {"status": "ok", "source": "memory<-open-meteo", "data": sim_daily(dest, rng, wet_ratio)}
    if r < 0.75:
        return {"status": "ok", "source": "team_13_weather", "data": sim_daily(dest, rng, wet_ratio)}
    if r < 0.87:
        return {"status": "stale", "source": "memory(stale)<-open-meteo", "data": sim_daily(dest, rng, wet_ratio)}
    return {"status": "fallback", "source": "team_09_travel/knowledge",
            "data": {"climate": dest["climate"], "assessment": kb.month_assessment(dest, date.today().month)}}


def sim_news(dest, rng):
    r = rng.random()
    if r < 0.55:
        arts = [{"title": t % dest["name"], "published": "%02d/12" % rng.randint(1, 8)}
                for t in rng.sample(NEWS_TPL, rng.randint(1, 2))]
        return {"status": "ok", "source": rng.choice(["vnexpress-rss", "team_10_news"]), "articles": arts}
    if r < 0.8:
        return {"status": "no_match", "source": "vnexpress-rss", "articles": []}
    return {"status": "unavailable", "source": None}


def sim_food(dest, rng):
    if rng.random() < 0.35:
        return {"status": "ok", "source": "team_08_food", "tips": rng.sample(dest["foods"], min(2, len(dest["foods"])))}
    return {"status": "none"}


def compute(text, label, rng):
    """Chạy đúng logic agent hiện tại với nhãn chuẩn -> (capability, status, output, draft)."""
    inp = {k: v for k, v in label.items() if k != "intent" and v is not None}
    cap = label["intent"]
    if cap in planner.NEEDS_DESTINATION and not inp.get("destination"):
        if inp.get("other_place"):
            cap = "unknown_place"
        elif cap == "travel_plan" and (inp.get("month") or inp.get("budget_vnd")):
            cap = "recommend_destination"
        else:
            cap = "clarify"
    elif cap == "recommend_destination" and inp.get("other_place") and not inp.get("month"):
        cap = "unknown_place"
    if inp.get("destination") and cap in ("destination_info", "clarify") and planner.WEATHER_Q.search(kb.norm(text)):
        cap, inp["ask_weather"] = "destination_info", True
    dest = kb.get_destination(inp.get("destination", "")) if inp.get("destination") else None
    if dest:
        w, n, f = sim_weather(dest, rng, inp.get("month")), sim_news(dest, rng), sim_food(dest, rng)
        planner.get_weather = lambda d, ctx, *a: w
        planner.get_news = lambda d, ctx: n
        planner.get_food = lambda d, ctx: f
    status, out, _ = planner.CAPS[cap](inp, planner.Ctx())
    return cap, status, out, planner.render_text(cap, status, out)


# ------------------------------------------------------------------ chấm điểm
OTHER_PLACES = {d["id"]: [a["name"] for o in kb.DESTINATIONS if o["id"] != d["id"] for a in o["attractions"]]
                for d in kb.DESTINATIONS}


def judge(ans, draft, text, cap, out):
    """Guard của agent + kiểm tra chất lượng cho câu 'chosen' (đủ ngày, không nhắc nơi khác, đủ dài)."""
    why, detail = llm.guard_check(ans, draft, text)
    if why:
        return why, detail
    if len(ans) < (200 if cap == "travel_plan" else 60):
        return "too_short", ""
    dest = kb.get_destination(out.get("destination") or out.get("name") or "") if isinstance(out, dict) else None
    if dest and any(p in ans for p in OTHER_PLACES[dest["id"]]):
        return "other_place", ""
    if cap == "travel_plan":
        for day in out["itinerary"]:
            if not re.search(r"[Nn]gày\s*%d\b" % day["day"], ans):
                return "missing_day", str(day["day"])
    return None, None


def corrupt(chosen, draft, rng):
    """Làm hỏng có chủ đích (chỉ dùng khi không có câu sai thật)."""
    kinds = ["new_number", "lang"]
    if not llm._WEATHER.search(draft.lower()):
        kinds.append("weather_claim")
    if not llm._DAYPLAN.search(draft):
        kinds.append("invented_itinerary")
    else:
        kinds.append("false_indoor")
    money = llm._MONEY.findall(chosen)
    if money:
        kinds.append("money")
    if "VƯỢT" in draft:
        kinds.append("budget_lie")
    kind = rng.choice(kinds)
    parts = chosen.split("\n")
    pos = max(1, len(parts) // 2)
    if kind == "new_number":
        add = rng.choice(["Bạn nên xuất phát lúc 6h30 sáng để tránh đông.", "Nhiệt độ ban ngày khoảng 27°C, rất dễ chịu.",
                          "Từ trung tâm đi chỉ mất khoảng 15 phút.", "Nên đặt bàn trước 19h vì quán rất đông."])
        parts.insert(pos, add)
    elif kind == "weather_claim":
        parts.insert(pos, rng.choice(["Thời tiết những ngày này nắng đẹp, rất hợp đi chơi.",
                                      "Dự báo tuần này trời mát, ít mưa nên bạn yên tâm nhé."]))
    elif kind == "invented_itinerary":
        parts.append("Ngày 1: dạo quanh trung tâm và chợ đêm. Ngày 2: đi tham quan ngoại thành và mua đặc sản.")
    elif kind == "false_indoor":
        parts.insert(pos, "Vì trời mưa nên mình đã đổi sang các điểm trong nhà cho bạn.")
    elif kind == "money":
        m = rng.choice(money)
        v = int(m[:-1].replace(".", ""))
        nv = max(100000, int(v * rng.choice([0.6, 0.8, 1.3]) // 100000 * 100000))
        return kind, chosen.replace(m, "{:,}".format(nv).replace(",", ".") + "đ", 1)
    elif kind == "budget_lie":
        bad = re.sub(r"[^.\n]*(vượt|VƯỢT|Vượt)[^.\n]*[.\n]?", "Ngân sách của bạn hoàn toàn đủ nhé. ", chosen, count=1)
        if bad != chosen:
            return kind, bad
        kind = "lang"
        parts.insert(pos, "This trip is perfect for your budget, enjoy!")
    else:
        parts.insert(pos, rng.choice(["This itinerary is perfect for you, enjoy your trip!",
                                      "Don't worry, the weather will be great."]))
    return kind, "\n".join(parts)


# ------------------------------------------------------------------ dữ liệu câu hỏi
def items_train(rng):
    rows = []
    for i, (text, label) in enumerate(SEEDS):
        g = "seed%03d" % i
        rows.append((g, "seed", text, label))
        paras = [p for p in PARA.get(i, []) if kb.norm(p) not in _seed_norm]
        if label.get("destination"):
            paras = [p for p in paras if (kb.find_destination(p) or {}).get("id") == label["destination"]]
        for p in rng.sample(paras, min(int(os.environ.get("PARAS", "1")), len(paras))):
            rows.append((g, "para", p, label))
    for i, (text, dest) in enumerate(WEATHER_SEEDS):
        rows.append(("wx%03d" % i, "weather", text, {"intent": "destination_info", "destination": dest}))
    return rows


def items_eval():
    rows = [("hard%02d" % i, "test_hard", t, l) for i, (t, l) in enumerate(TEST_HARD)]
    rows += [("wxt%02d" % i, "weather_test", t, {"intent": "destination_info", "destination": d})
             for i, (t, d) in enumerate(WEATHER_TEST)]
    return rows


def messages_for(text, draft):
    return [{"role": "system", "content": llm.SYSTEM_PROMPT},
            {"role": "user", "content": llm.guide_prompt(text, draft)}]


# ------------------------------------------------------------------ main
def process(item):
    gid, src, text, label, cap, status, out, draft = item
    if status in ("error", "out_of_scope"):     # agent không gọi LLM cho các trường hợp này
        return None
    msgs = messages_for(text, draft)
    key = "%s|%s" % (gid, text)
    cands = []
    for j, t in enumerate((0.5,) if os.environ.get("SKIP_TEACHER") != "1" else ()):
        a = gen(TEACHER, "t%d|%s" % (j, key), msgs, t)
        cands.append(("teacher", a) + judge(a or "", draft, text, cap, out))
    for j, t in enumerate((0.7, 0.9) if STUDENT else ()):
        a = gen(STUDENT, "s%d|%s" % (j, key), msgs, t)
        cands.append(("student", a) + judge(a or "", draft, text, cap, out))
    good = [c for c in cands if c[2] is None and c[1]]
    bad = [c for c in cands if c[2] is not None and c[1] and c[2] not in ("too_short", "missing_day")]
    fixed = None
    if os.environ.get("SKIP_TEACHER") != "1" and not any(c[0] == "teacher" for c in good):  # model thầy sai -> cho sửa 1 lần theo góp ý của guard
        first = next((c for c in cands if c[0] == "teacher" and c[1]), None)
        if first:
            fb = msgs + [{"role": "assistant", "content": first[1]},
                         {"role": "user", "content": llm.feedback_text(first[2], first[3])}]
            a = gen(TEACHER, "fix|%s" % key, fb, 0.3)
            r = judge(a or "", draft, text, cap, out)
            if r[0] is None and a:
                fixed = ("teacher_fixed", a, None, None)
                good.append(fixed)
    if os.environ.get("SKIP_TEACHER") != "1" and os.environ.get("EXTRA_TRY") == "1" \
            and not any(c[0].startswith("teacher") for c in good):
        # vẫn chưa có bản đạt -> thêm 1 lần viết (temp cao hơn) + 1 lần sửa theo góp ý
        a = gen(TEACHER, "t1|%s" % key, msgs, 0.8)
        r = judge(a or "", draft, text, cap, out)
        cands.append(("teacher", a) + r)
        if r[0] is None and a:
            good.append(cands[-1])
        elif a:
            bad.append(cands[-1])
            fb = msgs + [{"role": "assistant", "content": a},
                         {"role": "user", "content": llm.feedback_text(r[0], r[1])}]
            a2 = gen(TEACHER, "fix1|%s" % key, fb, 0.2)
            r2 = judge(a2 or "", draft, text, cap, out)
            if r2[0] is None and a2:
                fixed = ("teacher_fixed", a2, None, None)
                good.append(fixed)
    return {"gid": gid, "src": src, "text": text, "cap": cap, "status": status, "draft": draft,
            "msgs": msgs, "cands": cands, "good": good, "bad": bad, "fixed": fixed is not None}


def main():
    rng = random.Random(9)
    rows = items_train(rng)
    if os.environ.get("LIMIT"):
        rows = rows[: int(os.environ["LIMIT"])]
    # DỮ LIỆU tính tuần tự (compute thay hàm nguồn toàn cục), model gọi song song.
    items = []
    for gid, src, text, label in rows:
        cap, status, out, draft = compute(text, label, random.Random(kb.norm(text)))
        items.append((gid, src, text, label, cap, status, out, draft))
    print("prompts=%d" % len(items), flush=True)
    t0, done = time.time(), [0]

    def work(it):
        r = process(it)
        with _lock:
            done[0] += 1
            if done[0] % 10 == 0:
                print("[gen] %d/%d %.0fs" % (done[0], len(items), time.time() - t0), flush=True)
        return r

    with ThreadPoolExecutor(int(os.environ.get("WORKERS", "3"))) as ex:
        results = [r for r in ex.map(work, items) if r]

    sft, dpo = [], []
    stats = {"prompts": len(results), "guard_fail": {}, "teacher_pass": 0, "student_pass": 0,
             "teacher_total": 0, "student_total": 0, "teacher_fixed": 0, "no_chosen": 0,
             "rejected_real": 0, "rejected_synthetic": 0}
    drng = random.Random(3)
    for r in results:
        for who, a, why, _ in r["cands"]:
            stats[who + "_total"] += 1
            if why is None and a:
                stats[who + "_pass"] += 1
            elif why:
                stats["guard_fail"][why] = stats["guard_fail"].get(why, 0) + 1
        stats["teacher_fixed"] += r["fixed"]
        # chosen: ưu tiên model thầy; không có thì dùng câu ĐẠT GUARD của chính học trò (rejection sampling)
        teacher_good = [c for c in r["good"] if c[0].startswith("teacher")] or \
            [c for c in r["good"] if c[0] == "student"]
        if not teacher_good:
            stats["no_chosen"] += 1
            continue
        stats["chosen_from_student"] = stats.get("chosen_from_student", 0) + (teacher_good[0][0] == "student")
        # Mỗi câu hỏi: tối đa SFT_PER bản đạt (khác nhau) làm mẫu SFT, tối đa DPO_PER cặp (đạt, sai thật).
        goods = []
        for c in sorted(r["good"], key=lambda c: not c[0].startswith("teacher")):
            if c[1] not in [g[1] for g in goods]:
                goods.append(c)
        goods = goods[: int(os.environ.get("SFT_PER", "2"))]
        for g in goods:
            sft.append({"group": r["gid"], "src": r["src"], "cap": r["cap"],
                        "messages": r["msgs"] + [{"role": "assistant", "content": g[1]}]})
        real = sorted(r["bad"], key=lambda c: c[0] != "student")   # ưu tiên lỗi của chính học trò
        pairs = [(goods[i % len(goods)][1], b[1], "real:" + b[2]) for i, b in enumerate(real)]
        if not pairs:
            kind, rej = corrupt(goods[0][1], r["draft"], drng)
            pairs = [(goods[0][1], rej, "synthetic:" + kind)]
        for chosen, rej, kind in pairs[: int(os.environ.get("DPO_PER", "3"))]:
            stats["rejected_real" if kind.startswith("real") else "rejected_synthetic"] += 1
            dpo.append({"group": r["gid"], "src": r["src"], "kind": kind, "prompt": r["msgs"],
                        "chosen": [{"role": "assistant", "content": chosen}],
                        "rejected": [{"role": "assistant", "content": rej}]})

    groups = sorted({x["group"] for x in sft})
    drng.shuffle(groups)
    held = set(groups[: max(6, len(groups) // 10)])

    def dump(name, rows_):
        with open(os.path.join(OUT_DIR, name), "w", encoding="utf-8") as f:
            for x in rows_:
                f.write(json.dumps(x, ensure_ascii=False) + "\n")

    dump("sft_train.jsonl", [x for x in sft if x["group"] not in held])
    dump("sft_heldout.jsonl", [x for x in sft if x["group"] in held])
    dump("dpo_train.jsonl", [x for x in dpo if x["group"] not in held])
    dump("dpo_heldout.jsonl", [x for x in dpo if x["group"] in held])
    stats.update(sft=len(sft), dpo=len(dpo), heldout_groups=len(held), teacher=TEACHER, student=STUDENT,
                 dpo_kinds={k: sum(x["kind"] == k for x in dpo) for k in sorted({x["kind"] for x in dpo})},
                 minutes=round((time.time() - t0) / 60, 1))
    json.dump(stats, open(os.path.join(OUT_DIR, "summary.json"), "w", encoding="utf-8"), ensure_ascii=False, indent=2)
    print(json.dumps(stats, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
