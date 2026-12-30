# -*- coding: utf-8 -*-
"""So sánh ĐỌC HIỂU câu hỏi trong agent thật (model + luật): Gemini và Qwen travel-qwen-v2, trên 75 câu không có trong dữ liệu train.
python training/eval_nlu_gemini.py [giây nghỉ giữa 2 lần gọi Gemini]"""
import ast, json, os, sys, time
HERE = os.path.dirname(os.path.abspath(__file__)); ROOT = os.path.dirname(HERE)
sys.path[:0] = [ROOT, HERE]; os.chdir(ROOT); sys.stdout.reconfigure(encoding="utf-8")
import config, llm, planner, knowledge as kb
from seeds_v2 import TEST_HARD
from tests_nlu_34 import TESTS_34
tree = ast.parse(open(os.path.join(HERE, "eval_models.py"), encoding="utf-8").read())
V1 = next(ast.literal_eval(n.value) for n in tree.body if isinstance(n, ast.Assign) and getattr(n.targets[0], "id", "") == "TESTS")
config.GEMINI_CACHE = False      # đo thật, không lấy kết quả cũ
PAUSE = float(sys.argv[1]) if len(sys.argv) > 1 else 4.5
SLOTS = ("destination", "stops", "origin", "days", "people", "month", "budget_vnd", "style")
def gold(l):                                   # nơi trước đây ngoài kho, nay đã có dữ liệu
    l = dict(l)
    d = kb.get_destination(l["other_place"]) if l.get("other_place") else None
    if d: l["destination"] = d["id"]; l.pop("other_place")
    if l.get("stops"): l["destination"] = l["stops"][0]
    return l
def ok(k, p, g):
    a, b = p.get(k), g.get(k)
    if k == "budget_vnd" and b: return a in (b, b * (g.get("people") or 1))
    if k == "style": return a == b or {a, b} == {"budget", "backpacker"}
    if k == "stops" and not b: return True
    return a == b
def run(mode):
    config.NLU_MODEL = "gemini-3.1-flash-lite" if mode == "gemini" else "local"
    rows = []
    for name, tests in (("cũ", V1 + TEST_HARD), ("34 tỉnh", TESTS_34)):
        for t, l in tests:
            g, t0 = gold(l), time.time()
            llm._nlu.update(fails=0, open_until=0.0)
            cap, s, _, src = planner.understand(t); dt = time.time() - t0
            bad = [k for k in SLOTS if not ok(k, s, g)]
            if cap != g["intent"]: bad.insert(0, "intent")
            rows.append(dict(set=name, q=t, gold=g, cap=cap, slots={k: s[k] for k in SLOTS if k in s}, bad=bad, src=src, s=round(dt, 2)))
            if mode == "gemini": time.sleep(max(0, PAUSE - dt))
    return rows
res = {m: run(m) for m in ("local", "gemini")}
json.dump(res, open(os.path.join(HERE, "eval_nlu_gemini_results.json"), "w", encoding="utf-8"), ensure_ascii=False, indent=1)
for m, R in res.items():
    print("\n#####", m, {s: sum(r["src"] == s for r in R) for s in {r["src"] for r in R}})
    for name in ("cũ", "34 tỉnh"):
        S = [r for r in R if r["set"] == name]; n = len(S)
        f = lambda k: sum(k not in r["bad"] for r in S)
        print("%-8s n=%d intent %d, nơi đến %d, đúng hết mọi mục %d, trung vị %.2fs" % (name, n, f("intent"), f("destination"), sum(not r["bad"] for r in S), sorted(r["s"] for r in S)[n // 2]))
    for r in R:
        if r["bad"]: print("  ✗", r["q"], "|", ", ".join("%s: %s≠%s" % (k, r["cap"] if k == "intent" else r["slots"].get(k), r["gold"].get(k)) for k in r["bad"]), "" if r["src"] != "llm" or m == "local" else "(qwen)")
