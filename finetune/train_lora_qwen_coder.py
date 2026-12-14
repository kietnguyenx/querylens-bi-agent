# finetune/train_lora_qwen_coder.py
"""
QueryLens Production QLoRA Fine-Tuning (3-Source Domain Mix + Train/Eval Split).
Tối ưu chạy mượt trên Kaggle Free GPU Tesla T4 (16GB VRAM) trong ~35-45 phút.
"""
import argparse
import json
import torch
from datasets import Dataset, load_dataset
from peft import LoraConfig, prepare_model_for_kbit_training
from transformers import AutoModelForCausalLM, AutoTokenizer, BitsAndBytesConfig
from trl import SFTConfig, SFTTrainer

SYS_PROMPT = (
    "Bạn là Senior Data Analyst viết SQL chuẩn DuckDB. "
    "Chỉ viết duy nhất 1 câu SELECT hợp lệ và trả về JSON theo schema: "
    '{"intent": "normal_sql", "sql": "...", "chart_type": "bar|line|table", "x_col": "...", "y_col": "...", "explanation": "..."}'
)


def build_mixed_dataset(olist_jsonl: str, gretel_n: int = 900, spider_n: int = 400) -> Dataset:
    records = []

    # Nguồn 1: Dữ liệu Execution-Verified Olist + Self-Healing (nhân 3x để giữ trọng số domain)
    with open(olist_jsonl, "r", encoding="utf-8") as f:
        olist_rows = [json.loads(line) for line in f if line.strip()]
    records.extend(olist_rows * 3)
    print(f"[Mix 1/3] Olist Execution-Verified (x3): {len(olist_rows) * 3} samples")

    # Nguồn 2: gretelai/synthetic_text_to_sql (lọc ưu tiên câu trung bình/khó: aggregation, join, window, CTE)
    if gretel_n > 0:
        gretel = load_dataset("gretelai/synthetic_text_to_sql", split="train")
        hard_types = {"aggregation", "multiple_joins", "single_join", "window functions", "CTEs", "subqueries"}
        kept = 0
        for row in gretel:
            if row.get("sql_complexity") in hard_types or kept < gretel_n // 3:
                ans = json.dumps(
                    {
                        "intent": "normal_sql",
                        "sql": row["sql"],
                        "chart_type": "bar" if "GROUP BY" in row["sql"].upper() else "table",
                        "x_col": "",
                        "y_col": "",
                        "explanation": row.get("sql_explanation") or "Truy vấn SQL tổng hợp theo schema.",
                    },
                    ensure_ascii=False,
                )
                records.append(
                    {
                        "messages": [
                            {"role": "system", "content": SYS_PROMPT},
                            {"role": "user", "content": f"SCHEMA:\n{row['sql_context']}\n\nCÂU HỎI: {row['sql_prompt']}"},
                            {"role": "assistant", "content": ans},
                        ]
                    }
                )
                kept += 1
                if kept >= gretel_n:
                    break
        print(f"[Mix 2/3] Gretel Synthetic Text-to-SQL (Hard/Multi-domain): {kept} samples")

    # Nguồn 3: b-mc2/sql-create-context (lọc các câu có JOIN hoặc GROUP BY)
    if spider_n > 0:
        scc = load_dataset("b-mc2/sql-create-context", split="train")
        kept = 0
        for row in scc:
            sql_u = row["answer"].upper()
            if "JOIN" in sql_u or "GROUP BY" in sql_u:
                ans = json.dumps(
                    {
                        "intent": "normal_sql",
                        "sql": row["answer"],
                        "chart_type": "bar" if "GROUP BY" in sql_u else "table",
                        "x_col": "",
                        "y_col": "",
                        "explanation": "Truy vấn JOIN/GROUP BY chuẩn hóa.",
                    },
                    ensure_ascii=False,
                )
                records.append(
                    {
                        "messages": [
                            {"role": "system", "content": SYS_PROMPT},
                            {"role": "user", "content": f"SCHEMA:\n{row['context']}\n\nCÂU HỎI: {row['question']}"},
                            {"role": "assistant", "content": ans},
                        ]
                    }
                )
                kept += 1
                if kept >= spider_n:
                    break
        print(f"[Mix 3/3] SQL-Create-Context (JOIN/GROUP BY): {kept} samples")

    return Dataset.from_list(records).shuffle(seed=42)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--base_model", default="Qwen/Qwen2.5-Coder-7B-Instruct")
    parser.add_argument("--train_file", default="train_olist_sql.jsonl")
    parser.add_argument("--output_dir", default="./outputs/querylens-qwen2.5-coder-7b-lora")
    parser.add_argument("--epochs", type=int, default=2)
    parser.add_argument("--gretel_n", type=int, default=900)
    parser.add_argument("--spider_n", type=int, default=400)
    parser.add_argument("--hub_repo_id", default="")
    args = parser.parse_args()

    tokenizer = AutoTokenizer.from_pretrained(args.base_model, trust_remote_code=True)
    tokenizer.pad_token = tokenizer.eos_token
    tokenizer.padding_side = "right"

    bnb_config = BitsAndBytesConfig(
        load_in_4bit=True,
        bnb_4bit_quant_type="nf4",
        bnb_4bit_compute_dtype=torch.float16,
        bnb_4bit_use_double_quant=True,
    )

    model = AutoModelForCausalLM.from_pretrained(
        args.base_model,
        quantization_config=bnb_config,
        dtype=torch.float16,
        device_map={"": 0},
        trust_remote_code=True,
    )
    model.config.use_cache = False
    model = prepare_model_for_kbit_training(model)

    # LoRA r=32, alpha=64 — đủ sâu cho cú pháp SQL đa bảng + JSON Output
    lora_config = LoraConfig(
        r=32,
        lora_alpha=64,
        lora_dropout=0.05,
        bias="none",
        task_type="CAUSAL_LM",
        target_modules=["q_proj", "k_proj", "v_proj", "o_proj", "gate_proj", "up_proj", "down_proj"],
    )

    full_ds = build_mixed_dataset(args.train_file, args.gretel_n, args.spider_n)
    split_ds = full_ds.train_test_split(test_size=0.05, seed=42)
    print(f"Final Split -> Train: {len(split_ds['train'])} | Eval: {len(split_ds['test'])}")

    sft_config = SFTConfig(
        output_dir=args.output_dir,
        num_train_epochs=args.epochs,
        per_device_train_batch_size=2,
        per_device_eval_batch_size=2,
        gradient_accumulation_steps=4,
        learning_rate=1.5e-4,
        lr_scheduler_type="cosine",
        warmup_steps=20,
        fp16=False,
        bf16=False,
        gradient_checkpointing=True,
        logging_steps=15,
        eval_strategy="steps",
        eval_steps=60,
        save_strategy="epoch",
        optim="paged_adamw_8bit",
        max_length=1536,
        report_to="none",
    )

    trainer = SFTTrainer(
        model=model,
        args=sft_config,
        train_dataset=split_ds["train"],
        eval_dataset=split_ds["test"],
        peft_config=lora_config,
        processing_class=tokenizer,
    )

    trainer.train()
    trainer.save_model(args.output_dir)
    tokenizer.save_pretrained(args.output_dir)
    print(f"✅ Saved LoRA adapter -> {args.output_dir}")

    if args.hub_repo_id:
        trainer.model.push_to_hub(args.hub_repo_id)
        tokenizer.push_to_hub(args.hub_repo_id)
        print(f"🚀 Pushed to Hugging Face Hub -> https://huggingface.co/{args.hub_repo_id}")


if __name__ == "__main__":
    main()