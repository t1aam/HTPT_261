"""Sinh dataset fine-tune (SFT) cho Qwen từ knowledge base của Travel Agent.

Hai loại mẫu, định dạng chat "messages" (dùng được với TRL / Unsloth / LLaMA-Factory):
  1. NLU    : câu hỏi tự do -> JSON {intent, destination, days, budget_vnd, month, people, style}
              NHÃN sinh trực tiếp từ giá trị điền vào template (không phụ thuộc parser rule-based),
              trường nào câu hỏi không nhắc tới thì nhãn = null  -> dạy model KHÔNG bịa tham số.
  2. Rewrite: câu hỏi + bản nháp (số liệu đúng) -> câu trả lời giữ nguyên số liệu.

Chạy:  python training/build_dataset.py  -> training/travel_sft.jsonl
Không cần mạng (thời tiết/tin tức giả lập fallback).
"""

import json
import os
import random
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
os.environ.setdefault("LLM_BACKEND", "none")

import knowledge as kb   # noqa: E402
import llm               # noqa: E402
import planner           # noqa: E402

random.seed(42)
MODELFILE_SYSTEM = open(os.path.join(ROOT, "Modelfile"), encoding="utf-8").read() \
    .split('SYSTEM """')[1].split('"""')[0]
IDS = [d["id"] for d in kb.DESTINATIONS]

planner.get_weather = lambda dest, ctx: {"status": "fallback", "source": "travel/knowledge",
                                         "data": {"climate": dest["climate"]}}
planner.get_news = lambda dest, ctx: {"status": "skipped", "source": None}

# (intent, template). {name} = tên có dấu, {ascii} = không dấu, {money} = cách viết ngân sách
TEMPLATES = [
    ("travel_plan", "Lập lịch trình {days} ngày đi {name} tháng {month}, ngân sách {money}"),
    ("travel_plan", "lên kế hoạch du lịch {name} {days} ngày cho {people} người"),
    ("travel_plan", "Mình muốn đi {name} {days} ngày, có {money}, tháng {month} thì đi thế nào?"),
    ("travel_plan", "plan {days} ngay o {ascii} voi {money}"),
    ("travel_plan", "Lịch trình {days} ngày {name} kiểu tiết kiệm"),
    ("travel_plan", "Đi {name} {days} hôm vào tháng {month}, {people} người, nghỉ resort sang chảnh"),
    ("travel_plan", "{people} đứa sinh viên đi {ascii} {days} ngay, tui co {money}"),
    ("travel_plan", "Tư vấn giúp chuyến {name} {days} ngày"),
    ("travel_plan", "Cuối tháng {month} gia đình {people} người muốn đi {name} chừng {days} ngày"),
    ("travel_budget_estimate", "Đi {name} {days} ngày hết bao nhiêu tiền?"),
    ("travel_budget_estimate", "chi phi du lich {ascii} {days} ngay cho {people} nguoi"),
    ("travel_budget_estimate", "Dự toán chi phí {days} ngày ở {name} mức cao cấp"),
    ("travel_budget_estimate", "{days} ngày ở {name} tốn khoảng bao nhiêu?"),
    ("destination_info", "Giới thiệu về {name}"),
    ("destination_info", "{name} có gì chơi?"),
    ("destination_info", "Tháng {month} đi {name} có đẹp không?"),
    ("destination_info", "thong tin ve {ascii}"),
    ("destination_info", "Đến {name} nên ăn gì, chơi ở đâu?"),
    ("recommend_destination", "Tháng {month} nên đi đâu?"),
    ("recommend_destination", "Gợi ý điểm du lịch tháng {month} với {money}"),
    ("recommend_destination", "goi y di dau thang {month} cho sinh vien"),
    ("recommend_destination", "Có {money} thì nên đi đâu chơi {days} ngày?"),
]
MONEY_FORMATS = ["{m} triệu", "{m}tr", "{m} trieu", "{m} củ", "{full}đ", "{full} đồng"]


def money_text(m):
    full = "{:,}".format(m * 1_000_000).replace(",", ".")
    return random.choice(MONEY_FORMATS).format(m=m, full=full)


def make_sample(intent, tpl, d):
    v = {"days": random.randint(2, 7), "month": random.randint(1, 12),
         "people": random.randint(2, 5), "m": random.choice([3, 4, 5, 6, 8, 10, 12, 15, 20])}
    text = tpl.format(name=d["name"], ascii=d["aliases"][0], days=v["days"], month=v["month"],
                      people=v["people"], money=money_text(v["m"]))
    label = {"intent": intent, "destination": d["id"] if "{name}" in tpl or "{ascii}" in tpl else None,
             "days": v["days"] if "{days}" in tpl else None,
             "budget_vnd": v["m"] * 1_000_000 if "{money}" in tpl else None,
             "month": v["month"] if "{month}" in tpl else None,
             "people": v["people"] if "{people}" in tpl else None,
             "style": None}
    t = kb.norm(text)
    if any(w in t for w in ("sang chanh", "cao cap", "resort")):
        label["style"] = "luxury"
    elif any(w in t for w in ("tiet kiem", "sinh vien")):
        label["style"] = "budget"
    return text, label


def main():
    rows = []
    for d in kb.DESTINATIONS:
        for intent, tpl in TEMPLATES:
            for _ in range(2):
                text, label = make_sample(intent, tpl, d)
                rows.append({"messages": [
                    {"role": "system", "content": MODELFILE_SYSTEM},
                    {"role": "user", "content": llm.nlu_prompt(text, IDS)},
                    {"role": "assistant", "content": json.dumps(label, ensure_ascii=False)}]})
                # mẫu rewrite: 1/2 số câu để cân bằng
                if random.random() < 0.5:
                    slots = {k: v for k, v in label.items() if v is not None and k != "intent"}
                    status, out, _ = planner.CAPS[intent](slots, planner.Ctx())
                    draft = planner.render_text(intent, status, out)
                    rows.append({"messages": [
                        {"role": "system", "content": llm.SYSTEM_PROMPT},
                        {"role": "user", "content": llm.rewrite_prompt(text, draft)},
                        {"role": "assistant", "content": draft}]})
    random.shuffle(rows)
    path = os.path.join(ROOT, "training", "travel_sft.jsonl")
    with open(path, "w", encoding="utf-8") as f:
        for r in rows:
            f.write(json.dumps(r, ensure_ascii=False) + "\n")
    print("Đã ghi %d mẫu -> %s" % (len(rows), path))


if __name__ == "__main__":
    main()
