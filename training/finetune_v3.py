"""Train travel-writer v3 (Qwen2.5-3B-Instruct + LoRA): model VIẾT CÂU TRẢ LỜI trung thực cho agent.

  Giai đoạn 1 - SFT : học viết kiểu hướng dẫn viên từ câu trả lời model thầy (qwen2.5:7b) ĐÃ QUA GUARD.
  Giai đoạn 2 - DPO : học ưu tiên câu bám DỮ LIỆU hơn câu bịa. Câu 'rejected' phần lớn là lỗi THẬT của
                      chính model học trò (qwen2.5:3b) bị guard bắt: tự thêm giờ/nhiệt độ, nhận xét thời tiết
                      không có dữ liệu, tự viết lịch theo ngày, tên lạ, sai/mất số tiền, lẫn tiếng Anh.
Dữ liệu: training/data_v3 (build_dataset_v3.py). Kết quả: training/out_v3/{sft_merged, merged, train_summary.json}

Chạy:  .venv-train\\Scripts\\python training/finetune_v3.py      (STAGE=sft | dpo | all)
Trước khi chạy: `ollama stop <model>` để giải phóng VRAM (3B bf16 cần ~10GB khi train).
"""

import json
import os
import time

import torch
from datasets import load_dataset
from peft import LoraConfig
from transformers import AutoModelForCausalLM, AutoTokenizer
from transformers.trainer_utils import get_last_checkpoint
from trl import DPOConfig, DPOTrainer, SFTConfig, SFTTrainer

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
BASE = os.environ.get("BASE_MODEL", os.path.join(ROOT, "models", "Qwen2.5-3B-Instruct"))
DATA = os.path.join(HERE, "data_v3")
OUT = os.path.join(HERE, "out_v3")
STAGE = os.environ.get("STAGE", "all")
LORA = dict(r=16, lora_alpha=32, lora_dropout=0.05, task_type="CAUSAL_LM",
            target_modules=["q_proj", "k_proj", "v_proj", "o_proj", "gate_proj", "up_proj", "down_proj"])


def load_model(path):
    model = AutoModelForCausalLM.from_pretrained(path, dtype=torch.bfloat16, attn_implementation="sdpa")
    model.config.use_cache = False
    return model


SAVE_STEPS = int(os.environ.get("SAVE_STEPS", "5"))   # lưu checkpoint thường xuyên -> dừng giữa chừng vẫn chạy tiếp được


def last_ckpt(path):
    """Checkpoint gần nhất (nếu lần trước bị dừng giữa chừng) để train tiếp, không train lại từ đầu."""
    ck = get_last_checkpoint(path) if os.path.isdir(path) else None
    if ck:
        print("Tiếp tục từ checkpoint:", ck, flush=True)
    return ck


def save_merged(trainer, tok, name):
    merged = trainer.model.merge_and_unload()
    merged.save_pretrained(os.path.join(OUT, name), safe_serialization=True)
    tok.save_pretrained(os.path.join(OUT, name))


def stage_sft(summary):
    tok = AutoTokenizer.from_pretrained(BASE)

    def pc(row):
        return {"prompt": row["messages"][:-1], "completion": row["messages"][-1:]}
    tr = load_dataset("json", data_files=os.path.join(DATA, "sft_train.jsonl"), split="train")
    ev = load_dataset("json", data_files=os.path.join(DATA, "sft_heldout.jsonl"), split="train")
    tr = tr.map(pc, remove_columns=tr.column_names)
    ev = ev.map(pc, remove_columns=ev.column_names)
    args = SFTConfig(
        output_dir=os.path.join(OUT, "sft_ckpt"), num_train_epochs=float(os.environ.get("SFT_EPOCHS", "2")),
        per_device_train_batch_size=2, per_device_eval_batch_size=2, gradient_accumulation_steps=8,
        learning_rate=1e-4, lr_scheduler_type="cosine", warmup_steps=5, weight_decay=0.01,
        logging_steps=5, eval_strategy="epoch", save_strategy="steps", save_steps=SAVE_STEPS, save_total_limit=2,
        bf16=True, gradient_checkpointing=True, max_length=3072, completion_only_loss=True,
        report_to=[], dataloader_num_workers=0, seed=42)
    trainer = SFTTrainer(model=load_model(BASE), args=args, train_dataset=tr, eval_dataset=ev,
                         processing_class=tok, peft_config=LoraConfig(**LORA))
    ck = last_ckpt(args.output_dir)
    before = summary.get("sft_loss_before") or trainer.evaluate()["eval_loss"]
    summary["sft_loss_before"] = before
    t0 = time.time()
    trainer.train(resume_from_checkpoint=ck)
    m = trainer.evaluate()
    summary["sft"] = {"minutes": round((time.time() - t0) / 60, 1), "train_samples": len(tr),
                      "heldout_samples": len(ev), "heldout_loss_before": before,
                      "heldout_loss_after": m["eval_loss"], "log_history": trainer.state.log_history}
    print("SFT xong | heldout eval_loss %.4f -> %.4f" % (before, m["eval_loss"]), flush=True)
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
        per_device_train_batch_size=1, per_device_eval_batch_size=1, gradient_accumulation_steps=16,
        learning_rate=1e-5, lr_scheduler_type="cosine", warmup_steps=5, beta=0.1,
        logging_steps=5, eval_strategy="epoch", save_strategy="steps", save_steps=SAVE_STEPS, save_total_limit=2,
        bf16=True, gradient_checkpointing=True, max_length=3072, report_to=[],
        dataloader_num_workers=0, seed=42)
    trainer = DPOTrainer(model=load_model(sft_path), args=args, train_dataset=tr, eval_dataset=ev,
                         processing_class=tok, peft_config=LoraConfig(**LORA))
    ck = last_ckpt(args.output_dir)
    pick = lambda m: {k: v for k, v in m.items() if any(w in k for w in ("loss", "accurac", "margin"))}
    before = summary.get("dpo_before") or pick(trainer.evaluate())
    summary["dpo_before"] = before
    t0 = time.time()
    trainer.train(resume_from_checkpoint=ck)
    after = trainer.evaluate()
    summary["dpo"] = {"minutes": round((time.time() - t0) / 60, 1), "train_pairs": len(tr),
                      "heldout_pairs": len(ev), "heldout_before": before, "heldout_after": pick(after),
                      "log_history": trainer.state.log_history}
    print("DPO xong | heldout before=%s after=%s" % (before, pick(after)), flush=True)
    save_merged(trainer, tok, "merged")


def main():
    os.makedirs(OUT, exist_ok=True)
    path = os.path.join(OUT, "train_summary.json")
    summary = json.load(open(path, encoding="utf-8")) if os.path.exists(path) else {}
    summary["base"] = BASE
    sft_done = os.path.exists(os.path.join(OUT, "sft_merged", "config.json"))
    if STAGE == "sft" or (STAGE == "all" and not sft_done):     # SFT xong rồi thì lần chạy tiếp bỏ qua
        stage_sft(summary)
        json.dump(summary, open(path, "w", encoding="utf-8"), ensure_ascii=False, indent=1)
    if STAGE in ("dpo", "all"):
        stage_dpo(summary)
        json.dump(summary, open(path, "w", encoding="utf-8"), ensure_ascii=False, indent=1)


if __name__ == "__main__":
    main()
