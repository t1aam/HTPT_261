# -*- coding: utf-8 -*-
"""Tạo dữ liệu fine-tune Gemini (định dạng Vertex AI supervised tuning) cho phần ĐỌC HIỂU câu hỏi.
Nguồn: phần NLU của data_v2 (nhãn cũ chỉ có 10 nơi) + thay tên nơi để phủ đủ các nơi mới. KHÔNG chứa câu test.
Chỉ ghi file trên máy, không gửi đi đâu.  python training/build_gemini_sft.py"""
import ast, json, os, random, re, sys
HERE = os.path.dirname(os.path.abspath(__file__)); ROOT = os.path.dirname(HERE)
sys.path[:0] = [ROOT, HERE]; os.chdir(ROOT); sys.stdout.reconfigure(encoding="utf-8")
import knowledge as kb, llm
from seeds_v2 import TEST_HARD
from tests_nlu_34 import TESTS_34
random.seed(9)
tree = ast.parse(open(os.path.join(HERE, "eval_models.py"), encoding="utf-8").read())
V1 = next(ast.literal_eval(n.value) for n in tree.body if isinstance(n, ast.Assign) and getattr(n.targets[0], "id", "") == "TESTS")
TEST = {re.sub(r"\W+", " ", kb.norm(t)).strip() for t, _ in V1 + TEST_HARD + TESTS_34}
PER_PERSON = re.compile(r"(moi|mot|1) (nguoi|dua|ban)|/ ?(nguoi|ng)\b|dau nguoi")
KEYS = ("intent", "destination", "stops", "origin", "other_place", "days", "people", "month", "budget_vnd", "budget_per_person", "style")

def label(q, old):
    new = dict.fromkeys(KEYS); new.update({k: old.get(k) for k in KEYS if k in old})
    d = kb.get_destination(old["other_place"]) if old.get("other_place") else None
    if d: new["destination"], new["other_place"] = d["id"], None
    rule = kb.parse_text(q)[1]
    new["origin"], new["stops"] = rule.get("origin"), rule.get("stops")
    if rule.get("tour") or rule.get("destination") != new["destination"]: return None   # luật và nhãn lệch nhau: bỏ
    new["budget_per_person"] = bool(new["budget_vnd"] and PER_PERSON.search(kb.norm(q)))
    return new

rows, seen, drop = [], set(), 0
def add(q, lab, group):
    key = re.sub(r"\W+", " ", kb.norm(q)).strip()
    if key in TEST or key in seen: return
    seen.add(key); rows.append((group, q, lab))
names = {d["id"]: d["name"].split(" - ")[0] for d in kb.DESTINATIONS}
todo = []
for r in map(json.loads, open(os.path.join(HERE, "data_v2", "sft_train.jsonl"), encoding="utf-8")):
    if r["task"] != "nlu": continue
    q = r["messages"][1]["content"].split("Yêu cầu:")[-1].strip()
    lab = label(q, json.loads(r["messages"][2]["content"]))
    if lab is None: drop += 1; continue
    add(q, lab, r["group"])
    old = names.get(lab["destination"])
    if old and not lab["stops"] and not lab["origin"] and q.count(old) == 1: todo.append((r["group"], q, lab, old))
old10 = {"ha_noi", "da_nang", "hoi_an", "hue", "sa_pa", "ha_long", "da_lat", "nha_trang", "phu_quoc", "ho_chi_minh"}
for i, d in enumerate(x for x in names if x not in old10):            # mỗi nơi mới 4 câu
    for group, q, lab, old in random.sample(todo, 4):
        q2 = q.replace(old, names[d])
        if kb.parse_text(q2)[1].get("destination") == d: add(q2, dict(lab, destination=d), group)
groups = sorted({g for g, _, _ in rows}); random.shuffle(groups); val = set(groups[:len(groups) // 10])
out = os.path.join(HERE, "data_gemini"); os.makedirs(out, exist_ok=True); sysm = llm._nlu_system(); size = {}
for part in ("train", "validation"):
    R = [r for r in rows if (r[0] in val) == (part == "validation")]; random.shuffle(R)
    with open(os.path.join(out, "nlu_%s.jsonl" % part), "w", encoding="utf-8", newline="\n") as f:
        for _, q, lab in R:
            f.write(json.dumps({"systemInstruction": {"role": "system", "parts": [{"text": sysm}]}, "contents": [
                {"role": "user", "parts": [{"text": "Câu của khách: " + q}]},
                {"role": "model", "parts": [{"text": json.dumps(lab, ensure_ascii=False)}]}]}, ensure_ascii=False) + "\n")
    size[part] = len(R)
print(size, "bỏ", drop, "| số nơi có mặt:", len({l["destination"] for _, _, l in rows if l["destination"]}), "/", len(names))
for _, q, lab in random.sample(rows, 12): print(" ", q, "=>", {k: v for k, v in lab.items() if v})
