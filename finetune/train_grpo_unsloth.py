# finetune/train_grpo_unsloth.py
r"""
QueryLens v2.0 — Multi-Model Specialist Execution-Reward RL (GRPO / RLVR) + Unsloth Trainer.
Hỗ trợ tinh chỉnh các mô hình Open-Weight hàng đầu trên Hugging Face ngay trên Kaggle T4 16GB:
- `--preset qwen3-8b`        : `unsloth/Qwen3-8B-unsloth-bnb-4bit` (Cân bằng nhất: SQL + Tiếng Việt + Chiến lược)
- `--preset arctic-sql-7b`   : `Snowflake/Arctic-Text2SQL-R1-7B` (Chuyên biệt Enterprise Text-to-SQL RL từ Snowflake)
- `--preset qwen25-coder-14b`: `unsloth/Qwen2.5-Coder-14B-Instruct-bnb-4bit` (Sức mạnh SQL 14B kịch trần T4 16GB)
- `--preset qwen25-coder-7b` : `unsloth/Qwen2.5-Coder-7B-Instruct-bnb-4bit` (Baseline chuẩn gọn)

Verifiable Reward Function (RLVR 3 tầng):
  +0.3 JSON hợp lệ theo schema QueryLens
  +0.3 Vượt qua sqlglot AST Guardrail (single SELECT, allowlist, không PII/hàm cấm)
  +0.4 Thực thi thành công trực tiếp trên DuckDB thật (Execution-Verified!)
  -0.5 Khi vỡ JSON hoặc vi phạm bảo mật SQL.
"""
import argparse
import json
import os
import re
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from src.guardrails.ast_validator import validate_sql_ast
from src.olap.duckdb_engine import DuckDBEngine

_THINK_RE = re.compile(r"<think>.*?</think>", flags=re.DOTALL | re.IGNORECASE)
_REWARD_ENGINE: DuckDBEngine | None = None

# Presets đã tối ưu VRAM cho GPU Tesla T4 16GB (Unsloth 4-bit QLoRA)
MODEL_PRESETS: dict[str, dict] = {
    "qwen3-8b": {
        "model_name": "unsloth/Qwen3-8B-unsloth-bnb-4bit",
        "max_seq_length": 3072,
        "lora_r": 32,
        "max_prompt_length": 1536,
    },
    "arctic-sql-7b": {
        "model_name": "Snowflake/Arctic-Text2SQL-R1-7B",
        "max_seq_length": 3072,
        "lora_r": 32,
        "max_prompt_length": 1536,
    },
    "qwen25-coder-14b": {
        "model_name": "unsloth/Qwen2.5-Coder-14B-Instruct-bnb-4bit",
        "max_seq_length": 1536,
        "lora_r": 16,
        "max_prompt_length": 1024,
    },
    "qwen25-coder-7b": {
        "model_name": "unsloth/Qwen2.5-Coder-7B-Instruct-bnb-4bit",
        "max_seq_length": 4096,
        "lora_r": 32,
        "max_prompt_length": 1536,
    },
}


def _get_reward_engine() -> DuckDBEngine:
    global _REWARD_ENGINE
    if _REWARD_ENGINE is None:
        _REWARD_ENGINE = DuckDBEngine()
    return _REWARD_ENGINE


def extract_sql_from_completion(text: str) -> tuple[bool, str]:
    """Loại bỏ <think>...</think> (nếu là Qwen3 / Arctic-R1) rồi trích (is_valid_json, sql_string)."""
    raw = _THINK_RE.sub("", text or "").strip()
    start, end = raw.find("{"), raw.rfind("}")
    if start == -1 or end <= start:
        return False, ""
    try:
        obj = json.loads(raw[start : end + 1])
        sql = (obj.get("sql") or "").strip()
        return bool(sql), sql
    except Exception:
        return False, ""


def guardrail_and_execution_reward(completions: list, **kwargs) -> list[float]:
    """
    Verifiable Reward Function (RLVR 3 tầng) cho GRPOTrainer:
    - +0.3: JSON đúng schema QueryLens.
    - +0.3: Vượt qua sqlglot AST Validator.
    - +0.4: Thực thi thật trên DuckDB không lỗi (tổng +1.0).
    - -0.5: Vỡ JSON hoặc vi phạm bảo mật SQL.
    """
    engine = _get_reward_engine()
    rewards: list[float] = []
    for comp in completions:
        text = comp[0]["content"] if isinstance(comp, list) and comp else str(comp)
        ok_json, sql = extract_sql_from_completion(text)
        if not ok_json:
            rewards.append(-0.5)
            continue

        ast_res = validate_sql_ast(sql)
        if not ast_res.is_valid:
            rewards.append(-0.2)
            continue

        try:
            engine.execute_safe(ast_res.safe_sql, timeout_sec=1.5)
            rewards.append(1.0)
        except Exception:
            rewards.append(0.4)
    return rewards


def main():
    parser = argparse.ArgumentParser(description="QueryLens v2.0 Multi-Preset Unsloth + GRPO (RLVR) Trainer")
    parser.add_argument(
        "--preset",
        choices=list(MODEL_PRESETS.keys()),
        default="qwen3-8b",
        help="Chọn preset Open-Weight chuyên biệt tối ưu sẵn VRAM cho Kaggle T4 16GB",
    )
    parser.add_argument("--base_model", default="", help="Ghi đè model ID Hugging Face tùy ý")
    parser.add_argument("--train_file", default="data/eval/train_olist_sql.jsonl")
    parser.add_argument("--output_dir", default="./outputs/querylens-v2-grpo-lora")
    parser.add_argument("--hub_repo_id", default="", help="VD: ryannguyenx-26/querylens-qwen3-8b-grpo")
    parser.add_argument("--max_steps", type=int, default=120)
    parser.add_argument("--export_gguf", action="store_true", help="Xuất thêm GGUF Q4_K_M chạy Ollama/llama.cpp")
    args = parser.parse_args()

    preset_cfg = MODEL_PRESETS[args.preset]
    model_name = args.base_model.strip() or preset_cfg["model_name"]
    max_seq_len = int(preset_cfg["max_seq_length"])
    lora_r = int(preset_cfg["lora_r"])

    print(f"[QueryLens RLVR] Preset={args.preset} | Model={model_name} | max_seq={max_seq_len} | r={lora_r}")

    from datasets import Dataset
    from trl import GRPOConfig, GRPOTrainer
    from unsloth import FastLanguageModel

    model, tokenizer = FastLanguageModel.from_pretrained(
        model_name=model_name,
        max_seq_length=max_seq_len,
        load_in_4bit=True,
    )
    model = FastLanguageModel.get_peft_model(
        model,
        r=lora_r,
        lora_alpha=lora_r * 2,
        target_modules=["q_proj", "k_proj", "v_proj", "o_proj", "gate_proj", "up_proj", "down_proj"],
        use_gradient_checkpointing="unsloth",
    )

    prompts = []
    with open(args.train_file, encoding="utf-8") as f:
        for line in f:
            if not line.strip():
                continue
            row = json.loads(line)
            msgs = row.get("messages", [])
            if len(msgs) >= 2:
                prompts.append({"prompt": msgs[:2]})

    ds = Dataset.from_list(prompts)
    cfg = GRPOConfig(
        output_dir=args.output_dir,
        learning_rate=5e-6,
        per_device_train_batch_size=1,
        gradient_accumulation_steps=4,
        num_generations=4,
        max_prompt_length=int(preset_cfg["max_prompt_length"]),
        max_completion_length=512,
        max_steps=args.max_steps,
        logging_steps=10,
        report_to="none",
    )

    trainer = GRPOTrainer(
        model=model,
        processing_class=tokenizer,
        reward_funcs=[guardrail_and_execution_reward],
        args=cfg,
        train_dataset=ds,
    )
    trainer.train()
    model.save_pretrained(args.output_dir)
    tokenizer.save_pretrained(args.output_dir)
    print(f"Saved GRPO LoRA adapter -> {args.output_dir}")

    if args.hub_repo_id and os.environ.get("HF_TOKEN"):
        model.push_to_hub(args.hub_repo_id, token=os.environ["HF_TOKEN"])
        tokenizer.push_to_hub(args.hub_repo_id, token=os.environ["HF_TOKEN"])
        print(f"Pushed adapter -> https://huggingface.co/{args.hub_repo_id}")

    if args.export_gguf:
        gguf_dir = f"{args.output_dir}-gguf"
        model.save_pretrained_gguf(gguf_dir, tokenizer, quantization_method="q4_k_m")
        print(f"Exported GGUF (Q4_K_M) for Ollama/llama.cpp -> {gguf_dir}")


if __name__ == "__main__":
    main()
