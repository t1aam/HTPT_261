"""Log-loss (NLL/token) của base vs fine-tuned trên 20 câu hỏi viết tay KHÔNG nằm trong dataset train.

Chỉ tính loss trên phần câu trả lời (JSON nhãn chuẩn), giống completion_only_loss lúc train.
"""
import json, math, os, sys, time
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path[:0] = [ROOT, os.path.join(ROOT, "training")]
os.environ["LLM_BACKEND"] = "none"

import torch
from transformers import AutoModelForCausalLM, AutoTokenizer
import build_dataset as bd          # MODELFILE_SYSTEM, IDS (đúng prompt lúc train)
import eval_models as em            # TESTS (tập kiểm tra viết tay)
import llm

KEYS = ["intent", "destination", "days", "budget_vnd", "month", "people", "style"]
MODELS = {"base (Qwen2.5-1.5B-Instruct)": os.path.join(ROOT, "models", "Qwen2.5-1.5B-Instruct"),
          "fine-tuned (LoRA merged)": os.path.join(ROOT, "training", "out", "merged")}

# Kiểm tra rò rỉ: câu test có trùng câu nào trong dataset train không
train_users = set()
for line in open(os.path.join(ROOT, "training", "travel_sft.jsonl"), encoding="utf-8"):
    train_users.add(json.loads(line)["messages"][1]["content"])

samples = []
for text, gold in em.TESTS:
    label = {k: gold.get(k) for k in KEYS}
    msgs = [{"role": "system", "content": bd.MODELFILE_SYSTEM},
            {"role": "user", "content": llm.nlu_prompt(text, bd.IDS)}]
    samples.append((text, msgs, json.dumps(label, ensure_ascii=False)))
leak = sum(m[1]["content"] in train_users for _, m, _ in samples)

res = {}
for name, path in MODELS.items():
    tok = AutoTokenizer.from_pretrained(path)
    model = AutoModelForCausalLM.from_pretrained(path, dtype=torch.bfloat16).cuda().eval()
    tot_nll, tot_tok, per = 0.0, 0, []
    t0 = time.time()
    for text, msgs, target in samples:
        p_txt = tok.apply_chat_template(msgs, add_generation_prompt=True, tokenize=False)
        p_ids = tok(p_txt, add_special_tokens=False)["input_ids"]
        t_ids = tok(target + "<|im_end|>", add_special_tokens=False)["input_ids"]
        ids = torch.tensor([p_ids + t_ids]).cuda()
        with torch.no_grad():
            logits = model(ids).logits[0, :-1].float()
        logp = torch.log_softmax(logits, -1)
        tgt = ids[0, 1:]
        lp = logp[torch.arange(len(tgt)), tgt][len(p_ids) - 1:]        # chỉ phần câu trả lời
        nll = -lp.sum().item()
        tot_nll += nll; tot_tok += len(t_ids); per.append((text, nll / len(t_ids)))
    mean = tot_nll / tot_tok
    res[name] = {"logloss_per_token": mean, "perplexity": math.exp(mean), "tokens": tot_tok,
                 "worst": sorted(per, key=lambda x: -x[1])[:3], "seconds": round(time.time() - t0, 1)}
    del model; torch.cuda.empty_cache()

print(json.dumps({"n_test": len(samples), "test_in_train": leak, "results": res}, ensure_ascii=False, indent=1))
