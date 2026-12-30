"""Fine-tune LoRA cho Qwen2.5 trên dataset của Travel Agent, rồi merge để nạp vào Ollama.

Cài (một lần, trong venv riêng):
  python -m venv .venv-train
  .venv-train\Scripts\python -m pip install torch --index-url https://download.pytorch.org/whl/cu128
  .venv-train\Scripts\python -m pip install transformers peft trl datasets accelerate

Chạy:
  python training/build_dataset.py
  .venv-train\Scripts\python training/finetune_lora.py
  (đổi base: $env:BASE_MODEL="Qwen/Qwen2.5-0.5B-Instruct")

Tối ưu:
  * prompt/completion format -> loss CHỈ tính trên câu trả lời (completion_only_loss),
    model không phí công học thuộc prompt dài.
  * LoRA r=16 trên toàn bộ attention + MLP, bf16, gradient checkpointing -> vừa VRAM laptop.
  * Giữ 5% làm tập eval, chọn checkpoint có eval_loss thấp nhất.

Kết quả: training/out/lora (adapter) và training/out/merged (model đầy đủ, safetensors).
Nạp vào Ollama:  ollama create travel-qwen -f Modelfile.finetuned -q q4_K_M
"""

import json
import os
import time

import torch
from datasets import load_dataset
from peft import LoraConfig
from transformers import AutoModelForCausalLM, AutoTokenizer
from trl import SFTConfig, SFTTrainer

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
LOCAL_BASE = os.path.join(ROOT, "models", "Qwen2.5-1.5B-Instruct")
BASE = os.environ.get("BASE_MODEL", LOCAL_BASE if os.path.exists(LOCAL_BASE) else "Qwen/Qwen2.5-1.5B-Instruct")
DATA = os.path.join(HERE, "travel_sft.jsonl")
OUT = os.path.join(HERE, "out")
EPOCHS = float(os.environ.get("EPOCHS", "3"))


def to_prompt_completion(row):
    msgs = row["messages"]
    return {"prompt": msgs[:-1], "completion": msgs[-1:]}


def main():
    print("Base model:", BASE, "| CUDA:", torch.cuda.is_available())
    tok = AutoTokenizer.from_pretrained(BASE)
    model = AutoModelForCausalLM.from_pretrained(
        BASE, dtype=torch.bfloat16 if torch.cuda.is_available() else torch.float32,
        attn_implementation="sdpa")
    model.config.use_cache = False

    ds = load_dataset("json", data_files=DATA, split="train")
    ds = ds.map(to_prompt_completion, remove_columns=["messages"])
    ds = ds.train_test_split(test_size=0.05, seed=42)

    lora = LoraConfig(r=16, lora_alpha=32, lora_dropout=0.05, task_type="CAUSAL_LM",
                      target_modules=["q_proj", "k_proj", "v_proj", "o_proj",
                                      "gate_proj", "up_proj", "down_proj"])
    args = SFTConfig(
        output_dir=os.path.join(OUT, "ckpt"), num_train_epochs=EPOCHS,
        per_device_train_batch_size=4, per_device_eval_batch_size=4, gradient_accumulation_steps=4,
        learning_rate=2e-4, lr_scheduler_type="cosine", warmup_steps=5,
        logging_steps=5, eval_strategy="epoch", save_strategy="epoch", save_total_limit=1,
        load_best_model_at_end=True, metric_for_best_model="eval_loss",
        bf16=torch.cuda.is_available(), gradient_checkpointing=True,
        max_length=2048, completion_only_loss=True, report_to=[], dataloader_num_workers=0)
    trainer = SFTTrainer(model=model, args=args, train_dataset=ds["train"], eval_dataset=ds["test"],
                         processing_class=tok, peft_config=lora)
    trainer.model.print_trainable_parameters()

    t0 = time.time()
    trainer.train()
    minutes = (time.time() - t0) / 60
    metrics = trainer.evaluate()
    print("Train xong sau %.1f phút | eval_loss=%.4f" % (minutes, metrics["eval_loss"]))

    trainer.model.save_pretrained(os.path.join(OUT, "lora"))
    merged = trainer.model.merge_and_unload()
    merged.save_pretrained(os.path.join(OUT, "merged"), safe_serialization=True)
    tok.save_pretrained(os.path.join(OUT, "merged"))
    with open(os.path.join(OUT, "train_summary.json"), "w", encoding="utf-8") as f:
        json.dump({"base": BASE, "epochs": EPOCHS, "minutes": round(minutes, 1),
                   "eval_loss": metrics["eval_loss"], "train_samples": len(ds["train"]),
                   "log_history": trainer.state.log_history}, f, indent=2)
    print("Đã lưu adapter -> out/lora, model merge -> out/merged")


if __name__ == "__main__":
    main()
