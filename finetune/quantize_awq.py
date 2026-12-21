# finetune/quantize_awq.py
"""
Merge LoRA Adapter (ryannguyenx-26/querylens-qwen2.5-coder-7b-lora) vào Qwen2.5-Coder-7B-Instruct
và lượng tử hóa AWQ 4-bit để triển khai On-Premise qua vLLM.
"""
import argparse

import torch
from awq import AutoAWQForCausalLM
from peft import PeftModel
from transformers import AutoModelForCausalLM, AutoTokenizer


def main():
    parser = argparse.ArgumentParser(description="Merge LoRA & Quantize to AWQ 4-bit")
    parser.add_argument("--base_model", default="Qwen/Qwen2.5-Coder-7B-Instruct")
    parser.add_argument("--lora_dir", default="ryannguyenx-26/querylens-qwen2.5-coder-7b-lora")
    parser.add_argument("--merged_dir", default="./outputs/merged-fp16")
    parser.add_argument("--awq_dir", default="./outputs/querylens-qwen2.5-coder-7b-awq")
    args = parser.parse_args()

    print(f"1. Merging LoRA ({args.lora_dir}) into base model ({args.base_model})...")
    tokenizer = AutoTokenizer.from_pretrained(args.base_model, trust_remote_code=True)
    base = AutoModelForCausalLM.from_pretrained(
        args.base_model,
        dtype=torch.float16,
        device_map="auto",
        trust_remote_code=True,
    )
    merged = PeftModel.from_pretrained(base, args.lora_dir).merge_and_unload()
    merged.save_pretrained(args.merged_dir)
    tokenizer.save_pretrained(args.merged_dir)

    print("2. Quantizing merged FP16 weights to AWQ 4-bit (GEMM, group_size=128)...")
    quant_config = {"zero_point": True, "q_group_size": 128, "w_bit": 4, "version": "GEMM"}
    awq_model = AutoAWQForCausalLM.from_pretrained(args.merged_dir)
    awq_model.quantize(tokenizer, quant_config=quant_config)
    awq_model.save_quantized(args.awq_dir)
    tokenizer.save_pretrained(args.awq_dir)
    print(f"Saved AWQ 4-bit model -> {args.awq_dir}")


if __name__ == "__main__":
    main()
