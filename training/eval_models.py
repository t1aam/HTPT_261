"""Đánh giá model trước / sau fine-tune qua Ollama.

Bộ test viết tay (KHÁC template trong dataset) để đo khả năng tổng quát hóa.
Chỉ số:
  NLU    : json_valid, intent_acc, dest_acc, slot_acc (days/budget/month/people),
           hallucination = số slot model điền khi câu hỏi không nhắc tới
  Rewrite: pass = không chữ CJK + giữ nguyên số tiền của bản nháp
Chạy:  python training/eval_models.py qwen-base travel-qwen
"""

import json
import os
import sys
import time
import urllib.request

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
os.environ.setdefault("LLM_BACKEND", "none")

import config            # noqa: E402
import knowledge as kb   # noqa: E402
import llm               # noqa: E402
import planner           # noqa: E402

try:
    sys.stdout.reconfigure(encoding="utf-8")
except Exception:
    pass

planner.get_weather = lambda dest, ctx: {"status": "fallback", "source": "kb", "data": {}}
planner.get_news = lambda dest, ctx: {"status": "skipped", "source": None}
IDS = [d["id"] for d in kb.DESTINATIONS]

# (câu hỏi, nhãn) - chỉ ghi các trường được nhắc tới; trường không ghi = phải null
TESTS = [
    ("Cho mình lịch trình 4 ngày ở Đà Nẵng, 2 người, tầm 10 triệu", {"intent": "travel_plan", "destination": "da_nang", "days": 4, "people": 2, "budget_vnd": 10000000}),
    ("Đi Hà Giang được không? à thôi, đi Sa Pa 3 ngày đi", {"intent": "travel_plan", "destination": "sa_pa", "days": 3}),
    ("Phú Quốc 5 ngày tốn bao nhiêu tiền vậy", {"intent": "travel_budget_estimate", "destination": "phu_quoc", "days": 5}),
    ("tháng 7 đi đâu mát mẻ", {"intent": "recommend_destination", "month": 7}),
    ("Huế có món gì ngon", {"intent": "destination_info", "destination": "hue"}),
    ("du lich ha long 2 ngay 1 dem cho 4 nguoi", {"intent": "travel_plan", "destination": "ha_long", "days": 2, "people": 4}),
    ("Sài Gòn có gì vui không bạn", {"intent": "destination_info", "destination": "ho_chi_minh"}),
    ("Ngân sách 3tr thì nên đi đâu", {"intent": "recommend_destination", "budget_vnd": 3000000}),
    ("Lên plan đi Đà Lạt tháng 12 giúp mình, 3 ngày", {"intent": "travel_plan", "destination": "da_lat", "days": 3, "month": 12}),
    ("Dự trù kinh phí 6 ngày Nha Trang", {"intent": "travel_budget_estimate", "destination": "nha_trang", "days": 6}),
    ("Hội An tháng 10 có ngập không", {"intent": "destination_info", "destination": "hoi_an", "month": 10}),
    ("Thủ đô Hà Nội 2 ngày nên đi đâu", {"intent": "travel_plan", "destination": "ha_noi", "days": 2}),
    ("nhóm 5 đứa muốn đi biển tháng 6 với 4 củ mỗi người", {"intent": "recommend_destination", "month": 6, "people": 5, "budget_vnd": 4000000}),
    ("Đi Nha Trang nghỉ dưỡng cao cấp 3 ngày", {"intent": "travel_plan", "destination": "nha_trang", "days": 3, "style": "luxury"}),
    ("Tôi có 7.000.000đ, muốn đi Huế 3 ngày", {"intent": "travel_plan", "destination": "hue", "days": 3, "budget_vnd": 7000000}),
    ("Kể cho tôi nghe về Phú Quốc", {"intent": "destination_info", "destination": "phu_quoc"}),
    ("Mùa nào đi Sapa đẹp nhất", {"intent": "destination_info", "destination": "sa_pa"}),
    ("Lịch trình 5 ngày Đà Nẵng - Hội An", {"intent": "travel_plan", "destination": "da_nang", "days": 5}),
    ("Tháng 2 đi đâu ngắm hoa", {"intent": "recommend_destination", "month": 2}),
    ("Đi Hạ Long hết khoảng bao nhiêu cho 2 người 3 ngày", {"intent": "travel_budget_estimate", "destination": "ha_long", "days": 3, "people": 2}),
]
SLOTS = ["destination", "days", "budget_vnd", "month", "people", "style"]


def call(model, messages, json_mode):
    body = {"model": model, "messages": messages, "stream": False,
            "options": {"temperature": 0, "num_predict": 600}}
    if json_mode:
        body["format"] = "json"
    req = urllib.request.Request(config.OLLAMA_URL + "/api/chat", data=json.dumps(body).encode(),
                                 headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=120) as r:
        return json.loads(r.read())["message"]["content"]


def eval_model(model):
    s = {"json_valid": 0, "intent": 0, "dest": 0, "slot_ok": 0, "slot_total": 0, "halluc": 0,
         "rewrite_pass": 0, "n": len(TESTS)}
    t0 = time.time()
    for text, gold in TESTS:
        raw = call(model, [{"role": "user", "content": llm.nlu_prompt(text, IDS)}], True)
        try:
            pred = json.loads(raw)
            s["json_valid"] += 1
        except ValueError:
            pred = {}
        s["intent"] += pred.get("intent") == gold["intent"]
        s["dest"] += pred.get("destination") == gold.get("destination")
        for k in SLOTS:
            if k == "destination":
                continue
            g, p = gold.get(k), pred.get(k)
            if g is not None:
                s["slot_total"] += 1
                try:
                    s["slot_ok"] += p is not None and (int(p) == g if k != "style" else p == g)
                except (TypeError, ValueError):
                    pass
            elif p not in (None, "", 0, "null"):
                s["halluc"] += 1
        # rewrite
        slots = {k: v for k, v in gold.items() if k != "intent"}
        st, out, _ = planner.CAPS[gold["intent"]](slots, planner.Ctx())
        draft = planner.render_text(gold["intent"], st, out)
        ans = call(model, [{"role": "system", "content": llm.SYSTEM_PROMPT},
                           {"role": "user", "content": llm.rewrite_prompt(text, draft)}], False)
        s["rewrite_pass"] += llm.answer_ok(ans, draft) is None
    s["seconds"] = round(time.time() - t0, 1)
    return s


def main():
    models = sys.argv[1:] or ["qwen-base", "travel-qwen"]
    results = {}
    for m in models:
        print("Đánh giá %s ..." % m, flush=True)
        results[m] = eval_model(m)
    n = len(TESTS)
    print("\n%-14s %8s %8s %8s %8s %8s %9s %7s" % ("model", "json", "intent", "dest", "slots",
                                                   "halluc↓", "rewrite", "time"))
    for m, s in results.items():
        print("%-14s %7.0f%% %7.0f%% %7.0f%% %7.0f%% %8d %8.0f%% %6ss" % (
            m, 100 * s["json_valid"] / n, 100 * s["intent"] / n, 100 * s["dest"] / n,
            100 * s["slot_ok"] / max(1, s["slot_total"]), s["halluc"],
            100 * s["rewrite_pass"] / n, s["seconds"]))
    with open(os.path.join(ROOT, "training", "eval_results.json"), "w", encoding="utf-8") as f:
        json.dump(results, f, indent=2)


if __name__ == "__main__":
    main()
