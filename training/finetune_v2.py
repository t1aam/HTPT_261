"""Train travel-qwen v2: SFT (dữ liệu đa dạng) -> DPO (cặp tốt/tệ). LoRA, chạy được trên GPU laptop 8-12GB.

  Giai đoạn 1 - SFT  : học hiểu câu hỏi đa phong cách (JSON), hỏi lại khi mơ hồ, trả lời kiểu hướng dẫn viên.
                       Loss chỉ tính trên câu trả lời. Eval trên nhóm seed bị giữ lại (không rò rỉ paraphrase).
  Giai đoạn 2 - DPO  : từ model SFT, học ƯU TIÊN câu trả lời bám DỮ LIỆU hơn câu bịa giá/địa điểm,
                       lịch nhảy khu, nói dối ngân sách, đoán bừa, lan man ngoài phạm vi, lẫn ngôn ngữ.
Kết quả: training/out_v2/{sft_merged, merged, train_summary.json}

Chạy:  .venv-train\\Scripts\\python training/finetune_v2.py      (STAGE=sft | dpo | all)
"""

import json
import os
import time

import torch
from datasets import load_dataset
from peft import LoraConfig
from transformers import AutoModelForCausalLM, AutoTokenizer
from trl import DPOConfig, DPOTrainer, SFTConfig, SFTTrainer

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
BASE = os.environ.get("BASE_MODEL", os.path.join(ROOT, "models", "Qwen2.5-1.5B-Instruct"))
DATA = os.path.join(HERE, "data_v2")
OUT = os.path.join(HERE, "out_v2")
STAGE = os.environ.get("STAGE", "all")
LORA = dict(r=16, lora_alpha=32, lora_dropout=0.05, task_type="CAUSAL_LM",
            target_modules=["q_proj", "k_proj", "v_proj", "o_proj", "gate_proj", "up_proj", "down_proj"])


def load_model(path):
    model = AutoModelForCausalLM.from_pretrained(path, dtype=torch.bfloat16, attn_implementation="sdpa")
    model.config.use_cache = False
    return model


def save_merged(trainer, tok, name):
    merged = trainer.model.merge_and_unload()
    merged.save_pretrained(os.path.join(OUT, name), safe_serialization=True)
    tok.save_pretrained(os.path.join(OUT, name))


def stage_sft(summary):
    tok = AutoTokenizer.from_pretrained(BASE)
    cols = ["source", "group", "task"]
    def pc(row):
        return {"prompt": row["messages"][:-1], "completion": row["messages"][-1:]}
    tr = load_dataset("json", data_files=os.path.join(DATA, "sft_train.jsonl"), split="train")
    ev = load_dataset("json", data_files=os.path.join(DATA, "sft_heldout.jsonl"), split="train")
    tr = tr.map(pc, remove_columns=["messages"] + [c for c in cols if c in tr.column_names])
    ev = ev.map(pc, remove_columns=["messages"] + [c for c in cols if c in ev.column_names])
    args = SFTConfig(
        output_dir=os.path.join(OUT, "sft_ckpt"), num_train_epochs=float(os.environ.get("SFT_EPOCHS", "3")),
        per_device_train_batch_size=4, per_device_eval_batch_size=4, gradient_accumulation_steps=4,
        learning_rate=2e-4, lr_scheduler_type="cosine", warmup_steps=10, weight_decay=0.01,
        logging_steps=5, eval_strategy="epoch", save_strategy="epoch", save_total_limit=1,
        load_best_model_at_end=True, metric_for_best_model="eval_loss",
        bf16=True, gradient_checkpointing=True, max_length=2048, completion_only_loss=True,
        report_to=[], dataloader_num_workers=0, seed=42)
    trainer = SFTTrainer(model=load_model(BASE), args=args, train_dataset=tr, eval_dataset=ev,
                         processing_class=tok, peft_config=LoraConfig(**LORA))
    t0 = time.time()
    trainer.train()
    m = trainer.evaluate()
    summary["sft"] = {"minutes": round((time.time() - t0) / 60, 1), "train_samples": len(tr),
                      "heldout_samples": len(ev), "heldout_eval_loss": m["eval_loss"],
                      "log_history": trainer.state.log_history}
    print("SFT xong | heldout eval_loss=%.4f" % m["eval_loss"], flush=True)
    save_merged(trainer, tok, "sft_merged")
    del trainer
    torch.cuda.empty_cache()


def stage_dpo(summary):
    sft_path = os.path.join(OUT, "sft_merged")
    tok = AutoTokenizer.from_pretrained(sft_path)
    keep = ["prompt", "chosen", "rejected"]
    tr = load_dataset("json", data_files=os.path.join(DATA, "dpo_train.jsonl"), split="train")
    ev = load_dataset("json", data_files=os.path.join(DATA, "dpo_heldout.jsonl"), split="train")
    tr = tr.remove_columns([c for c in tr.column_names if c not in keep])
    ev = ev.remove_columns([c for c in ev.column_names if c not in keep])
    args = DPOConfig(
        output_dir=os.path.join(OUT, "dpo_ckpt"), num_train_epochs=float(os.environ.get("DPO_EPOCHS", "2")),
        per_device_train_batch_size=2, per_device_eval_batch_size=2, gradient_accumulation_steps=8,
        learning_rate=2e-5, lr_scheduler_type="cosine", warmup_steps=5, beta=0.1,
        logging_steps=5, eval_strategy="epoch", save_strategy="no",
        bf16=True, gradient_checkpointing=True, max_length=2048, report_to=[],
        dataloader_num_workers=0, seed=42)
    trainer = DPOTrainer(model=load_model(sft_path), args=args, train_dataset=tr, eval_dataset=ev,
                         processing_class=tok, peft_config=LoraConfig(**LORA))
    before = trainer.evaluate()
    t0 = time.time()
    trainer.train()
    after = trainer.evaluate()
    pick = lambda m: {k: v for k, v in m.items() if any(w in k for w in ("loss", "accurac", "margin"))}
    summary["dpo"] = {"minutes": round((time.time() - t0) / 60, 1), "train_pairs": len(tr),
                      "heldout_pairs": len(ev), "heldout_before": pick(before), "heldout_after": pick(after),
                      "log_history": trainer.state.log_history}
    print("DPO xong | heldout before=%s after=%s" % (pick(before), pick(after)), flush=True)
    save_merged(trainer, tok, "merged")


def main():
    os.makedirs(OUT, exist_ok=True)
    path = os.path.join(OUT, "train_summary.json")
    summary = json.load(open(path, encoding="utf-8")) if os.path.exists(path) else {}
    summary["base"] = BASE
    if STAGE in ("sft", "all"):
        stage_sft(summary)
        json.dump(summary, open(path, "w", encoding="utf-8"), ensure_ascii=False, indent=1)
    if STAGE in ("dpo", "all"):
        stage_dpo(summary)
        json.dump(summary, open(path, "w", encoding="utf-8"), ensure_ascii=False, indent=1)


if __name__ == "__main__":
    main()
