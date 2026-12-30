"""Đánh giá model VIẾT CÂU TRẢ LỜI trên câu hỏi CHƯA TỪNG TRAIN (TEST_HARD + WEATHER_TEST).

Giả lập đúng llm.write_answer của agent: lần 1 (temp 0.3) -> guard -> nếu sai, lần 2 có góp ý (temp 0.1).
Chỉ số:
  pass@1        lần viết đầu qua guard (không bịa)
  pass_final    qua guard sau tối đa 2 lần
  in_budget     qua guard VÀ tổng thời gian <= ANSWER_BUDGET_S (đúng như agent chạy thật)
  latency       giây / lần viết
  fail_reasons  lý do guard bắt (new_number, weather_claim, unknown_name, ...)
Kết quả: training/eval_v3_results.json + eval_v3_samples.md (câu trả lời mẫu để chấm tay).

Chạy:  python training/eval_v3.py qwen2.5:7b qwen2.5:3b travel-writer-v3
"""

import json
import os
import random
import sys
import time
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path[:0] = [os.path.dirname(HERE), HERE]
os.environ.setdefault("LLM_BACKEND", "none")

import build_dataset_v3 as b   # noqa: E402
import config                  # noqa: E402
import knowledge as kb         # noqa: E402
import llm                     # noqa: E402

BUDGET = config.ANSWER_BUDGET_S


API_ERRORS = {}


def call(model, messages, temperature):
    if llm.is_gemini(model):               # API ngoài: thử lại khi 429/503 (quá tải), đo cả độ trễ thật
        t0 = time.time()
        for attempt in range(3):
            try:
                return llm.gemini_chat(messages, model, temperature, 1000, timeout=30), time.time() - t0
            except Exception as err:
                API_ERRORS[model] = API_ERRORS.get(model, 0) + 1
                print("    api error: %s" % err, flush=True)
                time.sleep(2 * (2 ** attempt))
        return "", time.time() - t0
    body = {"model": model, "messages": messages, "stream": False, "keep_alive": "10m",
            "options": {"temperature": temperature, "num_predict": 1000, "num_ctx": 4096}}
    req = urllib.request.Request(b.OLLAMA, data=json.dumps(body).encode(), headers={"Content-Type": "application/json"})
    t0 = time.time()
    with urllib.request.urlopen(req, timeout=300) as resp:
        out = json.loads(resp.read())["message"]["content"].strip()
    return out, time.time() - t0


def evaluate(model, prompts):
    if not llm.is_gemini(model):
        call(model, [{"role": "user", "content": "hi"}], 0)      # nạp model trước, không tính giờ
    rows = []
    for gid, src, text, cap, out, draft in prompts:
        msgs = b.messages_for(text, draft)
        a1, s1 = call(model, msgs, 0.3)
        r1 = b.judge(a1, draft, text, cap, out)
        row = {"gid": gid, "src": src, "cap": cap, "text": text, "a1": a1, "why1": r1[0], "detail1": r1[1],
               "s1": round(s1, 1), "pass1": r1[0] is None}
        total, final = s1, r1[0] is None
        if not final:
            fb = msgs + [{"role": "assistant", "content": a1},
                         {"role": "user", "content": llm.feedback_text(r1[0], r1[1])}]
            a2, s2 = call(model, fb, 0.1)
            r2 = b.judge(a2, draft, text, cap, out)
            row.update(a2=a2, why2=r2[0], s2=round(s2, 1))
            total += s2
            final = r2[0] is None
        row.update(pass_final=final, total_s=round(total, 1), in_budget=final and total <= BUDGET)
        rows.append(row)
        print("  %-18s %-8s %-22s pass1=%s final=%s %.1fs" % (model, gid, cap, row["pass1"], final, total), flush=True)
    n = len(rows)
    reasons = {}
    for r in rows:
        if r["why1"]:
            reasons[r["why1"]] = reasons.get(r["why1"], 0) + 1
    lat = sorted(r["s1"] for r in rows)
    return {"model": model, "n": n,
            "pass@1": round(sum(r["pass1"] for r in rows) / n, 3),
            "pass_final": round(sum(r["pass_final"] for r in rows) / n, 3),
            "in_budget": round(sum(r["in_budget"] for r in rows) / n, 3),
            "latency_median_s": lat[n // 2], "latency_p90_s": lat[int(n * 0.9)],
            "fail_reasons_attempt1": reasons, "api_errors": API_ERRORS.get(model, 0),
            "empty_answers": sum(1 for r in rows if not r["a1"])}, rows


def main():
    models = sys.argv[1:] or ["qwen2.5:7b", "qwen2.5:3b"]
    prompts = []
    for gid, src, text, label in b.items_eval():
        cap, status, out, draft = b.compute(text, label, random.Random(kb.norm(text)))
        if status in ("error", "out_of_scope"):
            continue
        prompts.append((gid, src, text, cap, out, draft))
    print("eval prompts:", len(prompts), flush=True)
    path = os.path.join(HERE, "eval_v3_results.json")
    results = json.load(open(path, encoding="utf-8")) if os.path.exists(path) else {}
    samples = []
    for m in models:
        summary, rows = evaluate(m, prompts)
        results[m] = summary
        json.dump(results, open(path, "w", encoding="utf-8"), ensure_ascii=False, indent=2)
        json.dump(rows, open(os.path.join(HERE, "eval_v3_rows_%s.json" % m.replace(":", "_")), "w",
                             encoding="utf-8"), ensure_ascii=False, indent=1)
        print(json.dumps(summary, ensure_ascii=False), flush=True)
        samples.append("## %s\n" % m)
        for r in rows[:6]:
            samples.append("### %s (%s) — %s\n**Hỏi:** %s\n\n%s\n\n_guard lần 1: %s %s_\n" % (
                r["gid"], r["cap"], "ĐẠT" if r["pass_final"] else "TRƯỢT", r["text"], r["a1"],
                r["why1"] or "ok", r["detail1"] or ""))
    with open(os.path.join(HERE, "eval_v3_samples.md"), "a", encoding="utf-8") as f:
        f.write("\n".join(samples) + "\n")
    print(json.dumps(results, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
