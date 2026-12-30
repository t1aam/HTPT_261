"""Dataset v2 cho travel-qwen: đa dạng hơn, có hành vi hướng dẫn viên, có cặp DPO.

Nguồn dữ liệu (mỗi mẫu ghi trường "source" để báo cáo trung thực):
  seed        câu hỏi viết tay đa phong cách (training/seeds_v2.py)
  para        model thầy Qwen2.5-7B diễn đạt lại câu seed (lóng, không dấu, lịch sự, trộn tiếng Anh)
              -> CHỈ giữ nếu vẫn chứa đúng mọi con số/địa danh của nhãn (nhãn kế thừa từ seed)
  template    một phần nhỏ dữ liệu template v1 (giữ độ phủ cách viết tiền, số)
  guide       câu trả lời kiểu hướng dẫn viên do model thầy viết từ DỮ LIỆU do planner tính,
              -> CHỈ giữ nếu không thêm giá mới, không nhắc địa điểm nơi khác, đủ các ngày, không lẫn CJK
  dpo         cặp chosen/rejected: rejected = chosen bị làm hỏng theo lỗi thường gặp
              (sai giá, bịa địa điểm, lịch nhảy khu, nói dối ngân sách, đoán bừa thay vì hỏi lại,
               trả lời lan man ngoài phạm vi, lẫn ngôn ngữ)
TEST_HARD trong seeds_v2.py KHÔNG được dùng ở đây (kiểm tra bằng assert).

Chạy:  python training/build_dataset_v2.py   (cần Ollama có qwen2.5:7b; kết quả model thầy được cache)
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

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path[:0] = [ROOT, HERE]
os.environ.setdefault("LLM_BACKEND", "none")

import knowledge as kb        # noqa: E402
import llm                    # noqa: E402
import planner                # noqa: E402
import build_dataset as v1    # noqa: E402  (template v1)
from seeds_v2 import SEEDS, TEST_HARD  # noqa: E402
from paraphrases_claude import PARA    # noqa: E402

random.seed(7)
OUT_DIR = os.path.join(HERE, "data_v2")
os.makedirs(OUT_DIR, exist_ok=True)
CACHE = os.path.join(OUT_DIR, "teacher_cache.jsonl")
TEACHER = os.environ.get("TEACHER_MODEL", "qwen2.5:7b")
KEYS = ["intent", "destination", "days", "budget_vnd", "month", "people", "style", "other_place"]
IDS = [d["id"] for d in kb.DESTINATIONS]
V2_SYSTEM = open(os.path.join(ROOT, "Modelfile.v2"), encoding="utf-8").read() \
    .split('SYSTEM """')[1].split('"""')[0]
CJK = re.compile(r"[぀-ヿ㐀-鿿가-힯]")
MONEY = re.compile(r"\d{1,3}(?:\.\d{3})+đ")

test_texts = {kb.norm(t) for t, _ in TEST_HARD}
assert not (test_texts & {kb.norm(t) for t, _ in SEEDS}), "TEST_HARD bị lẫn vào SEEDS"


# ------------------------------------------------------------------ model thầy (cache)
_cache = {}
_lock = threading.Lock()
if os.path.exists(CACHE):
    for line in open(CACHE, encoding="utf-8"):
        r = json.loads(line)
        _cache[r["key"]] = r["out"]


def teacher(key, messages, temperature=0.7, max_tokens=700):
    if key in _cache:
        return _cache[key]
    body = {"model": TEACHER, "messages": messages, "stream": False,
            "options": {"temperature": temperature, "num_predict": max_tokens, "num_ctx": 4096}}
    req = urllib.request.Request("http://127.0.0.1:11434/api/chat", data=json.dumps(body).encode(),
                                 headers={"Content-Type": "application/json"})
    for attempt in range(3):
        try:
            with urllib.request.urlopen(req, timeout=300) as resp:
                out = json.loads(resp.read())["message"]["content"].strip()
            break
        except Exception as err:        # Ollama bận -> thử lại
            print("  teacher retry", attempt, err, flush=True)
            time.sleep(3)
    else:
        return None
    with _lock:
        _cache[key] = out
        with open(CACHE, "a", encoding="utf-8") as f:
            f.write(json.dumps({"key": key, "out": out}, ensure_ascii=False) + "\n")
    return out


def full_label(lab):
    return {k: lab.get(k) for k in KEYS}


def nlu_row(text, label, source, group):
    return {"source": source, "group": group, "task": "nlu", "messages": [
        {"role": "system", "content": V2_SYSTEM},
        {"role": "user", "content": llm.nlu_prompt(text, IDS)},
        {"role": "assistant", "content": json.dumps(full_label(label), ensure_ascii=False)}]}


# ------------------------------------------------------------------ 1. diễn đạt lại có kiểm tra nhãn
PARA_PROMPT = (
    "Viết lại câu hỏi du lịch sau theo 4 phong cách khác nhau, mỗi câu trên một dòng, đánh số 1-4:\n"
    "1) giới trẻ, có từ lóng/viết tắt; 2) gõ không dấu, có lỗi gõ nhẹ; 3) lịch sự, dài hơn, kể thêm hoàn cảnh; "
    "4) trộn vài từ tiếng Anh.\nBẮT BUỘC giữ nguyên mọi con số, địa danh và ý muốn hỏi; KHÔNG thêm địa danh, "
    "con số hay yêu cầu mới. Chỉ in 4 dòng.\n\nCâu gốc: %s")


def _num_ok(text, label):
    t = kb.norm(text).replace(".", "")
    nums = set(re.findall(r"\d+", t))
    for k in ("days", "people", "month"):
        v = label.get(k)
        if v and str(v) not in nums:
            if k == "people" and v in (1, 2) and any(w in t for w in ("mot minh", "1 minh", "vo chong",
                                                                         "ny", "nguoi yeu", "cap doi",
                                                                         "trang mat", "gau", "couple",
                                                                         "solo", "2 vo chong")):
                continue
            if k == "month" and v in (1, 2) and any(w in t for w in ("tet",)):
                continue
            return False
    b = label.get("budget_vnd")
    if b and not ({str(b), str(b // 1_000_000), ("%g" % (b / 1_000_000)).replace(".", "")} & nums):
        return False
    # không được thêm số lạ (ngoài số đã có trong câu gốc nhãn)
    allowed = {str(label.get(k)) for k in ("days", "people", "month") if label.get(k)}
    if b:
        allowed |= {str(b), str(b // 1_000_000)}
    extra = {n for n in nums if n not in allowed and len(n) <= 2 and n not in ("1", "2", "3", "4", "30")}
    return len(extra) <= 1


def para_ok(text, label, seed_text):
    if not text or CJK.search(text) or len(text) < 8 or len(text) > 300:
        return False
    if kb.norm(text) == kb.norm(seed_text) or kb.norm(text) in test_texts:
        return False
    found = kb.find_destination(text)
    if label.get("destination"):
        if not found or found["id"] != label["destination"]:
            return False
    elif found:
        return False
    if label.get("other_place") and kb.norm(label["other_place"]).split()[0] not in kb.norm(text):
        return False
    if not _num_ok(text, label):
        return False
    t = kb.norm(text)
    style_words = any(w in t for w in ("sang chanh", "cao cap", "luxury", "resort", "tiet kiem", "sinh vien",
                                       "phuot", "gia re"))
    if not label.get("style") and style_words and "resort" not in kb.norm(seed_text):
        return False
    return True


PARA_STATS = {"claude_kept": 0, "claude_rejected": 0, "teacher_kept": 0}


def paraphrases(idx, seed_text, label):
    """Ưu tiên biến thể viết tay (PARA); model thầy chỉ dùng khi USE_TEACHER_PARA=1."""
    res = []
    for line in PARA.get(idx, []):
        if para_ok(line, label, seed_text):
            res.append((line, "para_claude"))
            PARA_STATS["claude_kept"] += 1
        else:
            PARA_STATS["claude_rejected"] += 1
            print("  [para rejected]", line, flush=True)
    if os.environ.get("USE_TEACHER_PARA") != "1":
        return res
    out = teacher("para|" + seed_text, [{"role": "user", "content": PARA_PROMPT % seed_text}], 0.9, 400)
    for line in (out or "").splitlines():
        line = re.sub(r"^\s*\d[\).:-]\s*", "", line).strip().strip('"').strip()
        line = re.sub(r"^\(?[^)]{0,30}\)\s*[:\-]\s*", "", line) if line.startswith("(") else line
        if para_ok(line, label, seed_text):
            res.append((line, "para_teacher"))
            PARA_STATS["teacher_kept"] += 1
    return res


# ------------------------------------------------------------------ 2. DỮ LIỆU từ planner (giả lập nguồn ngoài)
def simulate_sources(rng):
    """Thời tiết/tin tức giả lập đa dạng để model học cách nói về status ok/fallback/partial."""
    w = rng.choice([
        {"status": "fallback", "source": "team_09_travel/knowledge", "data": {}},
        {"status": "ok", "source": "weather_agent", "data": {"condition": "rain", "rain_mm": 12}},
        {"status": "ok", "source": "weather_agent", "data": {"condition": "sunny", "temperature_c": 31}},
        {"status": "stale", "source": "memory(stale)<-weather_agent", "data": {"condition": "cloudy"}},
    ])
    n = rng.choice([{"status": "unavailable", "source": None}, {"status": "skipped", "source": None}])
    return w, n


def compute(text, label, rng):
    """Chạy đúng logic agent với nhãn chuẩn -> (capability, status, output, draft)."""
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
    w, n = simulate_sources(random.Random(kb.norm(text)))   # cố định theo câu hỏi
    planner.get_weather = lambda dest, ctx, *a: w
    planner.get_news = lambda dest, ctx: n
    status, out, _ = planner.CAPS[cap](inp, planner.Ctx())
    return cap, status, out, planner.render_text(cap, status, out)


# ------------------------------------------------------------------ 3. câu trả lời hướng dẫn viên + bộ lọc
OTHER_PLACES = {d["id"]: [a["name"] for o in kb.DESTINATIONS if o["id"] != d["id"] for a in o["attractions"]]
                for d in kb.DESTINATIONS}


NAME_STOP = {"chào", "ngày", "bạn", "buổi", "tháng", "đừng", "hãy", "nếu", "với", "kế", "tôi", "mình", "chúc",
             "sáng", "chiều", "tối", "trưa", "đây", "sau", "tiếp", "cuối", "đầu", "lưu", "chi", "tổng", "ngoài",
             "khi", "còn", "và", "bởi", "vì", "tuy", "để", "có", "các", "những", "một", "hai", "ba", "rất",
             "thời", "không", "nên", "cảm", "xin", "dưới", "trên", "giờ", "ngân", "mức", "đặc", "món", "ăn",
             "tham", "khám", "thưởng", "trải", "tận", "chuyến", "lịch", "thứ", "chủ", "cn", "t7",
             "thăm", "ghé", "đến", "đi", "xem", "dạo", "ngắm", "tắm", "khu", "phía", "vùng", "bắc", "nam",
             "đông", "tây", "trung", "tại", "ở", "từ", "gần", "quanh", "về", "cùng", "hoặc", "là"}


def _alnum(text):
    return re.sub(r"[^a-z0-9]+", " ", kb.norm(text)).strip()


KB_TEXT = {d["id"]: _alnum(json.dumps(d, ensure_ascii=False)) for d in kb.DESTINATIONS}
ALL_NAMES = _alnum(" | ".join(d["name"] for d in kb.DESTINATIONS) + " | Việt Nam | Miền Bắc | Miền Nam")


def unknown_names(ans, draft, dest_id=None):
    """Cụm tên riêng (>=2 từ viết hoa liên tiếp) không có trong DỮ LIỆU lẫn knowledge của điểm đến -> nghi bịa."""
    nd = " ".join([_alnum(draft), KB_TEXT.get(dest_id, ""), ALL_NAMES])
    bad, runs, cur = [], [], []
    for tok in re.findall(r"\w+|[^\w\s]", ans):
        if tok[0].isalpha() and tok[0].isupper():
            cur.append(tok)
        elif tok in ("-", "&") and cur:
            continue
        else:
            if cur:
                runs.append(cur)
            cur = []
    if cur:
        runs.append(cur)
    for words in runs:
        while words and words[0].lower() in NAME_STOP:
            words = words[1:]
        if len(words) >= 2 and _alnum(" ".join(words)) not in nd:
            bad.append(" ".join(words))
    return bad


def required_money(draft):
    """Số tiền BẮT BUỘC giữ: tổng chi phí (dòng 'Chi phí') và mọi số trong phần so với ngân sách."""
    req = []
    for line in draft.split("\n"):
        if line.startswith("Chi phí"):
            req += MONEY.findall(line.split("(")[0].split(". Các mức")[0])[:1]
        if "So với ngân sách" in line:
            req += MONEY.findall(line.split("So với ngân sách", 1)[1])
    return req


def guide_ok(ans, draft, cap, out):
    min_len = 200 if cap == "travel_plan" else 60
    if not ans or CJK.search(ans) or not (min_len <= len(ans) <= 2600):
        return False, "len/cjk"
    d_money, a_money = set(MONEY.findall(draft)), set(MONEY.findall(ans))
    if a_money - d_money:
        return False, "new_money"
    if any(m not in ans for m in required_money(draft)):
        return False, "lost_money"
    dest_id = (kb.get_destination(out.get("destination", "")) or {}).get("id") if isinstance(out, dict) else None
    if unknown_names(ans, draft, dest_id):
        return False, "unknown_name"
    if dest_id and any(p in ans for p in OTHER_PLACES[dest_id]):
        return False, "other_place"
    if cap == "travel_plan":
        for day in out["itinerary"]:
            if not re.search(r"[Nn]gày\s*%d\b" % day["day"], ans):
                return False, "missing_day"
    return True, "ok"


TEACHER_RULES = (
    "\n\nQUY TẮC BẮT BUỘC (dành cho người viết mẫu): viết 100% tiếng Việt; chép số tiền ĐÚNG định dạng như "
    "DỮ LIỆU (ví dụ 7.800.000đ), không đổi sang 'triệu'; chỉ nhắc các địa điểm, món ăn, lễ hội có trong DỮ LIỆU; "
    "không thêm địa điểm, khu du lịch, giá vé hay sự kiện nào khác; nếu DỮ LIỆU là câu hỏi lại thì chỉ hỏi lại "
    "và gợi ý đúng các nơi trong DỮ LIỆU.")


def guide_answer(text, draft, cap, out, key):
    why = "none"
    for attempt, temp in enumerate((0.5, 0.7, 0.3)):
        ans = teacher("g2_%d|%s" % (attempt, key), [
            {"role": "system", "content": llm.SYSTEM_PROMPT + TEACHER_RULES},
            {"role": "user", "content": llm.guide_prompt(text, draft)}], temp, 900)
        ok, why = guide_ok(ans, draft, cap, out)
        if ok:
            return ans, why
    return None, why


def guide_row(text, draft, answer, source, group):
    return {"source": source, "group": group, "task": "guide", "messages": [
        {"role": "system", "content": llm.SYSTEM_PROMPT},
        {"role": "user", "content": llm.guide_prompt(text, draft)},
        {"role": "assistant", "content": answer}]}


# ------------------------------------------------------------------ 4. rejected cho DPO
FAKE_PLACES = ["chợ nổi Cái Răng", "Vườn quốc gia Cát Tiên", "đảo Lý Sơn", "hồ Ba Bể", "Cầu Vàng"]


def corrupt(chosen, cap, status, out, rng, pool_plans):
    kinds = []
    money = MONEY.findall(chosen)
    if money:
        kinds.append("money")
    if cap in ("travel_plan", "destination_info"):
        kinds += ["fake_place", "scramble"] if cap == "travel_plan" else ["fake_place"]
    if cap == "travel_plan" and out["budget"].get("within_budget") is False:
        kinds.append("budget_lie")
    if cap == "travel_budget_estimate" and out.get("within_budget") is False:
        kinds.append("budget_lie")
    if status == "need_info":
        kinds = ["guess"]
    if status == "out_of_scope":
        kinds = ["oos_answer"]
    if status == "unsupported_destination":
        kinds = ["invent_unknown"]
    # lỗi đặc trưng của tình huống được ưu tiên; lẫn ngôn ngữ chỉ là lỗi phụ (25%)
    kind = rng.choice(kinds) if kinds and rng.random() < 0.75 else "lang"
    if kind == "money":
        m = rng.choice(money)
        v = int(m[:-1].replace(".", ""))
        nv = max(100000, int(v * rng.choice([0.5, 0.7, 1.4, 1.8]) // 100000 * 100000))
        return kind, chosen.replace(m, "{:,}".format(nv).replace(",", ".") + "đ", 1)
    if kind == "fake_place":
        dest_id = kb.get_destination(out.get("destination") or out.get("name", ""))["id"]
        place = rng.choice([p for p in FAKE_PLACES + OTHER_PLACES[dest_id][:6] if p not in chosen])
        add = rng.choice([" Đừng bỏ lỡ %s ngay gần đó nhé, vé chỉ khoảng 150.000đ!" % place,
                          " Mình khuyên bạn ghé thêm %s, chỉ cách khoảng 10 phút." % place])
        parts = chosen.split("\n")
        parts.insert(max(1, len(parts) // 2), add.strip())
        return kind, "\n".join(parts)
    if kind == "scramble":           # đổi chỗ hoạt động giữa các ngày -> nhảy khu, sai DỮ LIỆU
        acts = [a for d in out["itinerary"] for a in d["activities"]]
        if len(acts) >= 3:
            a, b = rng.sample([x for x in acts if x in chosen], 2) if sum(x in chosen for x in acts) >= 2 else (None, None)
            if a and b:
                tmp = "\x00"
                return kind, chosen.replace(a, tmp).replace(b, a).replace(tmp, b)
        return "lang", chosen + " This plan is perfect for you, enjoy your trip!"
    if kind == "budget_lie":
        bad = re.sub(r"[^.\n]*(vượt|VƯỢT|Vượt)[^.\n]*[.\n]?", "Ngân sách của bạn hoàn toàn đủ, không lo gì cả. ",
                     chosen, count=1)
        if bad != chosen:
            return kind, bad
        return "lang", chosen + " Don't worry about money!"
    if kind == "guess":              # đoán bừa cả lịch trình thay vì hỏi lại
        return kind, rng.choice(pool_plans) if pool_plans else "Bạn đi Đà Lạt 3 ngày nhé, chi phí 3.000.000đ."
    if kind == "oos_answer":
        return kind, rng.choice(["Hôm nay giá là 8.500.000đ, bạn yên tâm nhé!",
                                 "Câu trả lời là như sau: đây là thông tin mình tìm được, chắc chắn chính xác 100%.",
                                 "Được thôi! Mình sẽ giúp bạn ngay: kết quả là 2-1, trận đấu rất kịch tính."])
    if kind == "invent_unknown":
        place = out.get("place") or "nơi đó"
        return kind, ("Lịch trình %s: Ngày 1 tham quan trung tâm, Ngày 2 đi chợ đêm và thác nước nổi tiếng. "
                      "Chi phí khoảng 3.200.000đ/người, rất rẻ!" % place)
    # lang: lẫn ngôn ngữ (lỗi hay gặp của model nhỏ)
    parts = chosen.split("\n")
    parts.insert(max(1, len(parts) // 2), rng.choice(["我们推荐您早点预订酒店。", "This itinerary is optimized for maximum fun!",
                                                      "旅行愉快！"]))
    return "lang", "\n".join(parts)


# ------------------------------------------------------------------ main
def main():
    rng = random.Random(7)
    groups = []                                  # (group_id, source, text, label)
    for i, (text, label) in enumerate(SEEDS):
        groups.append(("seed%03d" % i, "seed", text, label))

    # Tách nhóm held-out theo seed (paraphrase đi cùng seed) -> eval không rò rỉ
    seed_ids = sorted({g for g, *_ in groups})
    rng.shuffle(seed_ids)
    heldout = set(seed_ids[: max(8, len(seed_ids) // 7)])

    nlu, guide, dpo, stats = [], [], [], {}
    t0 = time.time()
    for gi, (gid, src, text, label) in enumerate(list(groups)):
        nlu.append(nlu_row(text, label, "seed", gid))
        for p, psrc in paraphrases(gi, text, label):
            nlu.append(nlu_row(p, label, psrc, gid))
            groups.append((gid, "para", p, label))
        if gi % 10 == 0:
            print("[para] %d/%d  nlu=%d  %.0fs" % (gi, len(SEEDS), len(nlu), time.time() - t0), flush=True)

    # Template v1 (ít, để giữ độ phủ cách viết tiền)
    for j in range(140):
        d = rng.choice(kb.DESTINATIONS)
        intent, tpl = rng.choice(v1.TEMPLATES)
        text, label = v1.make_sample(intent, tpl, d)
        if kb.norm(text) in test_texts:
            continue
        nlu.append(nlu_row(text, label, "template", "tpl%03d" % j))
        groups.append(("tpl%03d" % j, "template", text, label))

    # Câu trả lời hướng dẫn viên: mọi seed + 1 paraphrase/nhóm + một phần template
    cand, seen_g = [], {}
    for gid, src, text, label in groups:
        if src == "seed" or (src == "para" and seen_g.get(gid, 0) < 1 and rng.random() < 0.4)                 or (src == "template" and rng.random() < 0.1):
            cand.append((gid, src, text, label))
            if src == "para":
                seen_g[gid] = seen_g.get(gid, 0) + 1
    plans_for_guess = []
    if os.environ.get("NLU_ONLY") == "1":
        cand = []
    # DỮ LIỆU tính tuần tự (compute() thay hàm thời tiết/tin tức toàn cục), model thầy gọi song song.
    items = [(gid, text) + compute(text, label, rng) for gid, src, text, label in cand]
    done = [0]

    def work(it):
        gid, text, cap, status, out, draft = it
        res = guide_answer(text, draft, cap, out, "%s|%s" % (gid, text))
        with _lock:
            done[0] += 1
            if done[0] % 10 == 0:
                print("[guide] %d/%d %.0fs" % (done[0], len(items), time.time() - t0), flush=True)
        return res

    with ThreadPoolExecutor(int(os.environ.get("TEACHER_WORKERS", "3"))) as ex:
        answers = list(ex.map(work, items))
    for (gid, text, cap, status, out, draft), (ans, why) in zip(items, answers):
        stats[why] = stats.get(why, 0) + 1
        if ans:
            guide.append(guide_row(text, draft, ans, "guide", gid))
            if cap == "travel_plan":
                plans_for_guess.append(ans)
            guide[-1]["_meta"] = {"cap": cap, "status": status, "out": out}
    print("[guide] kept=%d stats=%s" % (len(guide), stats), flush=True)

    for row in guide:
        meta = row.pop("_meta")
        chosen = row["messages"][2]["content"]
        kind, rejected = corrupt(chosen, meta["cap"], meta["status"], meta["out"], rng,
                                 [p for p in plans_for_guess if p != chosen])
        if rejected and rejected != chosen:
            dpo.append({"source": "dpo", "group": row["group"], "corruption": kind,
                        "prompt": row["messages"][:2], "chosen": [{"role": "assistant", "content": chosen}],
                        "rejected": [{"role": "assistant", "content": rejected}]})

    def dump(name, rows):
        with open(os.path.join(OUT_DIR, name), "w", encoding="utf-8") as f:
            for r in rows:
                f.write(json.dumps(r, ensure_ascii=False) + "\n")

    sft = nlu + guide
    dump("sft_train.jsonl", [r for r in sft if r["group"] not in heldout])
    dump("sft_heldout.jsonl", [r for r in sft if r["group"] in heldout])
    dump("dpo_train.jsonl", [r for r in dpo if r["group"] not in heldout])
    dump("dpo_heldout.jsonl", [r for r in dpo if r["group"] in heldout])
    summary = {
        "nlu_by_source": {s: sum(r["source"] == s for r in nlu)
                          for s in ("seed", "para_claude", "para_teacher", "template")},
        "para_stats": PARA_STATS,
        "guide": len(guide), "guide_filter": stats, "dpo": len(dpo),
        "dpo_by_corruption": {k: sum(r["corruption"] == k for r in dpo) for k in sorted({r["corruption"] for r in dpo})},
        "heldout_groups": len(heldout), "unique_nlu_texts": len({r["messages"][1]["content"] for r in nlu}),
        "teacher": TEACHER, "minutes": round((time.time() - t0) / 60, 1)}
    json.dump(summary, open(os.path.join(OUT_DIR, "summary.json"), "w", encoding="utf-8"),
              ensure_ascii=False, indent=2)
    print(json.dumps(summary, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
