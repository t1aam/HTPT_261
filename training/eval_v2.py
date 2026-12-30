"""Đánh giá base vs v1 vs v2 trên dữ liệu KHÔNG dùng để train.

  A. Hiểu câu hỏi (NLU, sinh JSON greedy) trên TEST_HARD (30 câu viết tay, đa phong cách) + TESTS v1 (20 câu):
     json hợp lệ, đúng intent, đúng điểm đến (kể cả phải null khi địa danh lạ), đúng slot, số slot tự bịa,
     độ đúng riêng cho clarify / out_of_scope / địa danh lạ.
  B. Log-loss (nats/token) trên nhãn chuẩn của TEST_HARD (chỉ phần câu trả lời).
  C. Câu trả lời hướng dẫn viên trên prompt của dpo_heldout:
     - tỉ lệ đạt bộ lọc bám dữ liệu (không thêm giá, giữ giá, không địa điểm nơi khác, đủ ngày, không CJK)
     - độ chính xác ưu tiên: logP(chosen) > logP(rejected)
Lưu ý: dùng prompt NLU v2 cho mọi model (v1 chưa từng thấy intent clarify/out_of_scope và other_place).
Chạy:  .venv-train\\Scripts\\python training/eval_v2.py
"""

import json
import math
import os
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path[:0] = [ROOT, HERE]
os.environ["LLM_BACKEND"] = "none"

import torch                                         # noqa: E402
from transformers import AutoModelForCausalLM, AutoTokenizer  # noqa: E402

import build_dataset_v2 as bd                         # noqa: E402
import eval_models as v1eval                          # noqa: E402
import llm                                            # noqa: E402
from seeds_v2 import TEST_HARD                        # noqa: E402

MODELS = {
    "base": os.path.join(ROOT, "models", "Qwen2.5-1.5B-Instruct"),
    "v1": os.path.join(HERE, "out", "merged"),
    "v2": os.path.join(HERE, "out_v2", "merged"),
}
if os.environ.get("ONLY"):
    MODELS = {k: v for k, v in MODELS.items() if k in os.environ["ONLY"].split(",")}
SLOTS = ["destination", "days", "budget_vnd", "month", "people", "style"]
NLU_TESTS = [(t, l, "hard") for t, l in TEST_HARD] + [(t, l, "v1") for t, l in v1eval.TESTS]
DPO_HELD = [json.loads(l) for l in open(os.path.join(HERE, "data_v2", "dpo_heldout.jsonl"), encoding="utf-8")]


def chat_ids(tok, msgs, add_gen=True):
    txt = tok.apply_chat_template(msgs, add_generation_prompt=add_gen, tokenize=False)
    return tok(txt, add_special_tokens=False)["input_ids"]


@torch.no_grad()
def generate(model, tok, msgs, max_new):
    ids = torch.tensor([chat_ids(tok, msgs)]).cuda()
    out = model.generate(ids, max_new_tokens=max_new, do_sample=False, pad_token_id=tok.eos_token_id)
    return tok.decode(out[0, ids.shape[1]:], skip_special_tokens=True).strip()


@torch.no_grad()
def answer_logp(model, tok, msgs, answer):
    p = chat_ids(tok, msgs)
    a = tok(answer + "<|im_end|>", add_special_tokens=False)["input_ids"]
    ids = torch.tensor([p + a]).cuda()
    logp = torch.log_softmax(model(ids).logits[0, :-1].float(), -1)
    tgt = ids[0, 1:]
    lp = logp[torch.arange(len(tgt)), tgt][len(p) - 1:]
    return lp.sum().item(), len(a)


def nlu_eval(model, tok):
    s = {"n": 0, "json_valid": 0, "intent": 0, "dest": 0, "slot_ok": 0, "slot_total": 0, "halluc": 0,
         "clarify": [0, 0], "oos": [0, 0], "unknown_place": [0, 0], "hard_intent": [0, 0], "errors": []}
    tot_nll = tot_tok = 0
    for text, gold, split in NLU_TESTS:
        msgs = [{"role": "system", "content": bd.V2_SYSTEM},
                {"role": "user", "content": llm.nlu_prompt(text, bd.IDS)}]
        raw = generate(model, tok, msgs, 120)
        s["n"] += 1
        try:
            pred = json.loads(raw[raw.find("{"): raw.rfind("}") + 1])
            s["json_valid"] += 1
        except ValueError:
            pred = {}
        ok_int = pred.get("intent") == gold["intent"]
        s["intent"] += ok_int
        s["dest"] += (pred.get("destination") or None) == gold.get("destination")
        for k in SLOTS:
            g, p = gold.get(k), pred.get(k)
            if g is not None:
                s["slot_total"] += 1
                s["slot_ok"] += str(p) == str(g)
            elif p not in (None, "", "null"):
                s["halluc"] += 1
        for key, cond in (("clarify", gold["intent"] == "clarify"), ("oos", gold["intent"] == "out_of_scope"),
                          ("unknown_place", bool(gold.get("other_place")))):
            if cond:
                s[key][1] += 1
                s[key][0] += ok_int and not pred.get("destination")
        if split == "hard":
            s["hard_intent"][1] += 1
            s["hard_intent"][0] += ok_int
        if not ok_int and len(s["errors"]) < 6:
            s["errors"].append((text, gold["intent"], pred.get("intent")))
        if split == "hard":                                   # log-loss trên nhãn chuẩn
            nll, n = answer_logp(model, tok, msgs, json.dumps(bd.full_label(gold), ensure_ascii=False))
            tot_nll -= nll
            tot_tok += n
    n = s["n"]
    res = {"json_valid_%": 100 * s["json_valid"] / n, "intent_%": 100 * s["intent"] / n,
           "dest_%": 100 * s["dest"] / n, "slot_%": 100 * s["slot_ok"] / max(1, s["slot_total"]),
           "halluc_slots": s["halluc"], "hard_intent_%": 100 * s["hard_intent"][0] / s["hard_intent"][1]}
    for k in ("clarify", "oos", "unknown_place"):
        res[k + "_%"] = 100 * s[k][0] / max(1, s[k][1])
    res["hard_logloss"] = tot_nll / tot_tok
    res["hard_perplexity"] = math.exp(res["hard_logloss"])
    res["intent_errors"] = s["errors"]
    return res


def guide_eval(model, tok):
    passed, pref, reasons, samples = 0, 0, {}, []
    for i, row in enumerate(DPO_HELD):
        msgs = row["prompt"]
        draft = msgs[1]["content"].split("DỮ LIỆU (số liệu đã đúng):\n", 1)[1].split("\n\nHãy trả lời")[0]
        ans = generate(model, tok, msgs, 700)
        meta_cap = "travel_plan" if draft.startswith("Lịch trình") else "other"
        out = {}
        if meta_cap == "travel_plan":                     # dựng lại số ngày để kiểm tra "đủ các ngày"
            days = draft.count("\n  Ngày ")
            out = {"itinerary": [{"day": d} for d in range(1, days + 1)]}
            name = draft.split(" ở ", 1)[1].split(" (", 1)[0]
            out["destination"] = name
        ok, why = bd.guide_ok(ans, draft, meta_cap, out)
        passed += ok
        reasons[why] = reasons.get(why, 0) + 1
        c, _ = answer_logp(model, tok, msgs, row["chosen"][0]["content"])
        r, _ = answer_logp(model, tok, msgs, row["rejected"][0]["content"])
        pref += c > r
        if i < 2:
            samples.append(ans[:700])
    n = len(DPO_HELD)
    return {"guide_pass_%": 100 * passed / n, "guide_fail_reasons": reasons,
            "preference_acc_%": 100 * pref / n, "n_prompts": n, "sample_answers": samples}


def main():
    results = {"n_nlu": len(NLU_TESTS), "n_guide": len(DPO_HELD)}
    for name, path in MODELS.items():
        if not os.path.exists(path):
            print("skip", name, path)
            continue
        t0 = time.time()
        tok = AutoTokenizer.from_pretrained(path)
        model = AutoModelForCausalLM.from_pretrained(path, dtype=torch.bfloat16).cuda().eval()
        results[name] = {"nlu": nlu_eval(model, tok), "guide": guide_eval(model, tok),
                         "seconds": round(time.time() - t0)}
        print(name, json.dumps({k: v for k, v in results[name]["nlu"].items() if k != "intent_errors"},
                               ensure_ascii=False), flush=True)
        print(name, {k: v for k, v in results[name]["guide"].items() if k != "sample_answers"}, flush=True)
        del model
        torch.cuda.empty_cache()
    json.dump(results, open(os.path.join(HERE, "eval_v2_results.json"), "w", encoding="utf-8"),
              ensure_ascii=False, indent=1)


if __name__ == "__main__":
    main()
