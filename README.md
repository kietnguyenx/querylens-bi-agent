# QueryLens

**Guardrailed Text-to-SQL & Autonomous BI Agent** built on **DuckDB + Parquet**, **LangGraph**, **3-Layer SQL Guardrails**, and a **Hybrid LLM Router** (Cloud API with Auto-Fallback + Fine-Tuned On-Premise `Qwen2.5-Coder-7B` via vLLM).

[![CI](https://github.com/kietnguyenx/querylens-bi-agent/actions/workflows/ci.yml/badge.svg)](https://github.com/kietnguyenx/querylens-bi-agent/actions/workflows/ci.yml)
[![Python 3.11+](https://img.shields.io/badge/Python-3.11%2B-3776AB?logo=python&logoColor=white)](https://www.python.org/)
[![FastAPI](https://img.shields.io/badge/FastAPI-0.115%2B-009688?logo=fastapi&logoColor=white)](https://fastapi.tiangolo.com/)
[![DuckDB](https://img.shields.io/badge/DuckDB-OLAP%20Parquet-FFF000?logo=duckdb&logoColor=black)](https://duckdb.org/)
[![LangGraph](https://img.shields.io/badge/LangGraph-Multi--Agent-1C3C3C)](https://langchain-ai.github.io/langgraph/)
[![Hugging Face](https://img.shields.io/badge/Hugging%20Face-LoRA%20Adapter-FFD21E?logo=huggingface&logoColor=black)](https://huggingface.co/ryannguyenx-26/querylens-qwen2.5-coder-7b-lora)
[![License: MIT](https://img.shields.io/badge/License-MIT-green.svg)](LICENSE)

---

## Overview

Naive Text-to-SQL prototypes fail in production for four predictable reasons: prompt/SQL injection, unverified LLM-generated DDL/DML, expensive full-table scans on raw transactional tables, and inconsistent KPI definitions across teams.

**QueryLens** addresses these failure modes with a deterministic, defense-in-depth BI architecture:

1. **Two-Tier OLAP Storage & Semantic Governance:** Raw Olist E-Commerce data is ingested into ZSTD-compressed **Detail** and pre-aggregated **Gold Mart** Parquet tables queried in-process by DuckDB. Business KPIs (`net_revenue`, `gross_revenue`, `aov`, `late_delivery_rate`, `cancellation_rate`) and dataset UI metadata are governed centrally in `configs/metrics_registry.yaml`.
2. **3-Layer Deterministic Guardrails:**
   - **Layer 1 — 0-Token Topical & Injection Guard:** Blocks out-of-scope chitchat, prompt injection, and SQL injection before invoking any LLM.
   - **Layer 2 — `sqlglot` AST Validator:** Enforces a single read-only `SELECT` statement, table allowlist, PII column denylist (`customer_unique_id`), forbidden I/O functions (`read_parquet`, `read_csv`, `http_get`), and automatic `LIMIT` injection.
   - **Layer 3 — `EXPLAIN` Cost-Gate:** Parses DuckDB query plans to reject unfiltered full-table scans on large `detail_*` tables and forces routing to `gold_*` marts or date-partitioned filters.
3. **Stateful LangGraph Agent with Multi-Turn Memory, HITL, Self-Healing & SSE Streaming:** Detects ambiguous metrics (e.g., *"doanh thu"*) and pauses for Human-in-the-Loop (HITL) clarification, preserves multi-turn SQL context for follow-up drilldowns, automatically repairs invalid SQL up to 2 attempts, streams live node progress via **Server-Sent Events (`/api/query/stream`)**, and caches repeated queries via a normalized **TTL Query Cache** (`0-token`, `<5 ms`).
4. **Hybrid Model Gateway (A/B Routing, Backoff Retry, Shadow Eval & Fine-Tuned Local Model):** Supports `Gemini 3.5 Flash-Lite` with exponential backoff retry on transient `503`/`429` spikes and automatic **OpenRouter** fallback, configurable **A/B traffic splitting** (`AB_ROUTING_ENABLED`, `AB_VLLM_TRAFFIC_PCT`), accurate cross-node token/cost telemetry, and an on-premise **QLoRA fine-tuned `Qwen2.5-Coder-7B-Instruct`** ([`ryannguyenx-26/querylens-qwen2.5-coder-7b-lora`](https://huggingface.co/ryannguyenx-26/querylens-qwen2.5-coder-7b-lora)) served via **vLLM (AWQ 4-bit)**.
5. **LLM Observability (Langfuse) & Standalone MCP Server:** Attaches **Langfuse** tracing callbacks & generation telemetry (`model`, `provider`, `tokens`, `cost_usd`, `prompt_version`) with graceful no-op fallback when unset. Exposes all guardrailed OLAP/Metric tools as a standalone **Model Context Protocol (MCP) Server** (`python -m src.mcp_server` via `FastMCP`).
6. **Modular Precision Data Workbench UI:** Pure HTML5 / ES6 Modules / CSS Design Tokens + **Plotly.js** 5-mode visualization (`Bar`, `Line/Area`, `Donut`, `Scatter`, `Table`), **Interactive Editable SQL Re-run (`/api/sql/execute`, 0-token)**, **Bring-Your-Own CSV/Parquet Drag-and-Drop Upload**, **Zero-Login Cross-Device QR Workspace Sync (`SQLite + ?ws=`)**, SQL Audit Lineage card, and `.xlsx` audit workbook export.

---

## System Architecture

```mermaid
flowchart LR
    U["User Query (Web UI)"] --> L1["Layer 1: 0-Token Topical & Injection Guard"]
    L1 -- Blocked --> OUT["Guardrail Rejection"]
    L1 -- Safe --> MR["Metric Registry & HITL Resolver"]
    MR -- Ambiguous KPI --> HITL["Pause: User Selects Metric"]
    HITL --> GEN["SQL Generator (Hybrid LLM Router)"]
    MR -- Resolved --> GEN
    GEN --> L2["Layer 2: sqlglot AST Validator"]
    L2 --> L3["Layer 3: DuckDB EXPLAIN Cost-Gate"]
    L2 -- Invalid --> HEAL["Self-Healing SQL Loop (<=2 retries)"]
    L3 -- Full-Scan Blocked --> HEAL
    HEAL --> L2
    L3 -- Approved --> DB["DuckDB Read-Only OLAP (Gold/Detail Parquet)"]
    DB -- Runtime Error --> HEAL
    DB -- Rows + Latency --> BI["Plotly.js 5-Mode Canvas + SQL Audit + .xlsx Export"]
```

---

## Verified Benchmarks & Stress Test

All numbers below were measured locally via `pytest`, `scripts/eval_benchmark.py`, and `scripts/stress_test_10m.py`:

| Evaluation Suite | Metric | Measured Result |
| :--- | :--- | :--- |
| **Unit, Concurrency, MCP, SSE & Trajectory Tests** (`pytest -v`) | Pass Rate | **27 / 27 (100%)** |
| **Static Lint Analysis** (`ruff check src tests scripts finetune`) | Lint Errors | **0 Errors** |
| **Adversarial Guardrails CI Gate** (`data/eval/adversarial_sql.json`) | Attack Block Rate | **10 / 10 (100.0%)** |
| **Olist Gold Mart Sanity** (`data/eval/golden_queries.json`) | Median DuckDB Latency | **3.83 ms** (`10 / 10` valid) |
| **Live Text-to-SQL Benchmark** (`Gemini 3.5 Flash-Lite`, Prompt `v1.2.0`) | Execution Accuracy (`EX%`) | **9 / 10 (90.0%)** (`p50: 2.37s`) |
| **10,000,000-Row Stress Test** (Parquet ZSTD, 10.47 MB Detail) | Detail Full-Scan Latency | **85.62 ms** |
| **10,000,000-Row Stress Test** (2.15 KB Gold Mart) | Gold Mart Latency | **4.78 ms** (**17.9x speedup**) |

### QLoRA Fine-Tuning Convergence (`Qwen2.5-Coder-7B-Instruct`, `r=32, alpha=64`)

Trained on Kaggle Tesla T4 (16 GB VRAM) for 2 epochs (382 steps, ~1.05M tokens) using a 3-source domain mix (1,528 train / 81 held-out validation samples). Weights published at [`ryannguyenx-26/querylens-qwen2.5-coder-7b-lora`](https://huggingface.co/ryannguyenx-26/querylens-qwen2.5-coder-7b-lora).

| Training Metric | Initial (Step 15 / 60) | Final (Step 382 — Epoch 2.0) |
| :--- | :---: | :---: |
| **Train Loss** | `1.398` | **`0.182`** |
| **Validation Loss (5% Held-Out)** | `0.310` | **`0.251`** |
| **Train Mean Token Accuracy** | `73.35%` | **`94.45%`** |
| **Validation Mean Token Accuracy** | `91.77%` | **`93.05%`** |

---

## Project Structure

```text
QueryLens/
├── configs/
│   ├── metrics_registry.yaml       # Semantic KPI formulas, HITL rules & dynamic dataset UI config
│   └── schema_policy.yaml          # AST table allowlist, PII denylist, EXPLAIN cost-gate thresholds
├── data/
│   └── eval/
│       ├── golden_queries.json     # 10 ground-truth Olist BI queries for EX% benchmarking
│       ├── adversarial_sql.json    # 10 adversarial prompts & SQL injection/full-scan test cases
│       └── train_olist_sql.jsonl   # 103 Execution-Verified synthetic + self-healing training samples
├── finetune/
│   ├── build_exec_dataset.py       # Execution-guided synthetic distillation & DuckDB rejection sampling
│   ├── train_lora_qwen_coder.py    # 3-source domain-mix QLoRA (r=32) script for Kaggle T4 16GB
│   ├── quantize_awq.py             # LoRA merge + AWQ 4-bit quantization
│   └── serve_vllm.sh               # On-premise vLLM OpenAI-compatible server launcher (port 8001)
├── scripts/
│   ├── ingest_olist_duckdb.py      # Raw Olist CSV -> ZSTD Detail & Gold Mart Parquet pipeline
│   ├── eval_benchmark.py           # Offline guardrail audit & live EX% benchmark runner
│   └── stress_test_10m.py          # 1M-10M row DuckDB/Parquet stress benchmark
├── src/
│   ├── config.py                   # Pydantic Settings (DuckDB, A/B Router, Langfuse) & YAML loaders
│   ├── mcp_server.py               # Standalone FastMCP Server exposing guardrailed OLAP & KPI tools
│   ├── observability/
│   │   └── tracing.py              # Langfuse CallbackHandler & generation span logger (graceful no-op)
│   ├── agents/
│   │   ├── state.py                # Typed LangGraph state & Pydantic SQLPlanOutput
│   │   ├── llm_router.py           # ContextVar Hybrid Router (Gemini -> OpenRouter fallback / vLLM)
│   │   ├── sql_agent.py            # DuckDB SQL planner & self-healing prompt builder
│   │   └── graph.py                # Compiled LangGraph state machine
│   ├── guardrails/
│   │   ├── topical_guard.py        # Layer 1: 0-token topical & injection filter
│   │   ├── ast_validator.py        # Layer 2: sqlglot AST static policy validator
│   │   └── explain_gate.py         # Layer 3: EXPLAIN (FORMAT JSON) cost-gate
│   ├── olap/
│   │   ├── duckdb_engine.py        # In-memory DuckDB view manager for Parquet layers
│   │   ├── metric_registry.py      # Semantic alias matcher & HITL ambiguity detector
│   │   └── driver_analysis.py      # Deterministic Python MoM contribution breakdown
│   ├── api/
│   │   ├── main.py                 # FastAPI entrypoint (/api/dashboard, /api/query, /api/export/excel)
│   │   ├── schemas.py              # API Pydantic request contracts
│   │   └── services/
│   │       └── dashboard_service.py # Dynamic KPI & sparkline hydration from YAML + DuckDB
│   └── ui/
│       ├── index.html              # 2-view Workbench shell (Home Bento + 60/40 BI Canvas)
│       ├── exporter.py             # Multi-sheet .xlsx audit workbook generator
│       ├── css/                    # Modular design tokens, components & workbench styles
│       └── js/                     # Modular ES6 client (api, store, dropdowns, Plotly charts, app)
├── tests/                          # Unit, AST/EXPLAIN, metric registry & LangGraph trajectory tests
├── .github/workflows/ci.yml        # GitHub Actions automated test pipeline
├── Dockerfile
├── docker-compose.yml
├── requirements.txt
└── run.py
```

---

## Quickstart

### 1. Environment Setup

```bash
git clone https://github.com/kietnguyenx/querylens-bi-agent.git
cd querylens-bi-agent
python -m venv .venv

# Windows PowerShell
.\.venv\Scripts\Activate.ps1
# Linux / macOS
# source .venv/bin/activate

pip install -r requirements.txt
cp .env.example .env
```

Edit `.env` and set your API key(s):

```env
APP_HOST=127.0.0.1
APP_PORT=8020
LLM_PROVIDER=cloud
GEMINI_API_KEY=your_gemini_api_key
OPENROUTER_API_KEY=               # Optional: enables automatic fallback on 429/network errors
```

### 2. Ingest Olist Dataset into Parquet Gold/Detail Marts

Download the [Brazilian E-Commerce Public Dataset by Olist](https://www.kaggle.com/datasets/olistbr/brazilian-ecommerce) into `data/raw/`, then run:

```bash
python scripts/ingest_olist_duckdb.py
```

### 3. Run the Application

```bash
python run.py
```

Open `http://127.0.0.1:8020` in your browser.

### 4. Run with Docker

```bash
docker compose up --build -d
```

---

## Testing & Benchmarking

```bash
# Run full unit, concurrency, MCP & LangGraph trajectory test suite
pytest -v

# Run offline 3-layer adversarial guardrail CI gate (0 LLM tokens, exits 1 on regression)
python scripts/eval_benchmark.py --mode guardrails --strict

# Run live Text-to-SQL Execution Accuracy (EX%) benchmark
python scripts/eval_benchmark.py --mode full

# Run A/B Shadow Comparison (Cloud vs. Local vLLM: EX%, Latency p50/p95, $/1k queries)
python scripts/eval_benchmark.py --mode shadow_compare --providers gemini,vllm

# Start standalone MCP Server (FastMCP) for external MCP clients
python -m src.mcp_server

# Run 10-million-row DuckDB + Parquet ZSTD stress test
python scripts/stress_test_10m.py --rows 10000000
```

---

## Fine-Tuning & On-Premise Serving (`Qwen2.5-Coder-7B`)

1. **Generate Execution-Verified Training Data (Local):**
   ```bash
   python finetune/build_exec_dataset.py --target 100
   ```
2. **Train QLoRA (`r=32, alpha=64`) on Kaggle T4 GPU (3-Source Mix: Olist Execution-Verified + `gretelai/synthetic_text_to_sql` + `b-mc2/sql-create-context`):**
   ```bash
   python finetune/train_lora_qwen_coder.py \
       --train_file data/eval/train_olist_sql.jsonl \
       --epochs 2 \
       --hub_repo_id "ryannguyenx-26/querylens-qwen2.5-coder-7b-lora"
   ```
3. **Quantize to AWQ 4-bit & Serve On-Premise via vLLM:**
   ```bash
   python finetune/quantize_awq.py --lora_dir ./outputs/querylens-qwen2.5-coder-7b-lora
   bash finetune/serve_vllm.sh ./outputs/querylens-qwen2.5-coder-7b-awq
   ```

---

## License

MIT License.
