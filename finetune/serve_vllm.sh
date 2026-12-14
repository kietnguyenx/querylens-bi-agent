#!/usr/bin/env bash
# finetune/serve_vllm.sh — Khởi chạy On-Premise vLLM Server (OpenAI-Compatible) trên cổng 8001
set -euo pipefail

MODEL_PATH="${1:-./outputs/querylens-qwen2.5-coder-7b-awq}"

exec vllm serve "$MODEL_PATH" \
  --host 0.0.0.0 \
  --port 8001 \
  --quantization awq \
  --dtype half \
  --max-model-len 4096 \
  --gpu-memory-utilization 0.85 \
  --served-model-name querylens-qwen2.5-coder-7b
