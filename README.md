# QueryLens v2.1

**Universal Enterprise Data, Guardrailed Text-to-SQL & Marketing Strategy Copilot** built on **DuckDB + Parquet**, **BM25 Schema & Few-Shot SQL RAG**, **Auto-PII 3-Layer SQL Guardrails**, **LangGraph (`PostgresSaver` / `SqliteSaver` Checkpointer, HITL Cost-Gate, Self-Healing & Grounded Strategy Agent)**, **Neon/Supabase PostgreSQL Persistence**, **FastMCP Server**, **Langfuse Observability**, **Normalized TTL Cache + `slowapi` Rate Limiting**, and a **Multi-Provider Hybrid Model Gateway** (Gemini → Hugging Face Inference Router → OpenRouter + Fine-Tuned On-Premise `Qwen2.5-Coder-7B` / `Qwen3-8B` RLVR).

[![Live Demo](https://img.shields.io/badge/Live%20Demo-querylensbi.onrender.com-1C6E52?logo=render&logoColor=white)](https://querylensbi.onrender.com)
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

1. **Universal Plug-and-Play Data Connector Hub, Column Value Profiling & BM25 Schema RAG:** Connects read-only to enterprise **PostgreSQL, MySQL, SQLite**, **Google Sheets**, multi-sheet **Excel (`.xlsx` with Vietnamese Unicode column normalization)**, **CSV**, and **Parquet** sources via DuckDB extensions (with Olist E-Commerce preserved as an instant Sample Sandbox). A lightweight **BM25 + Bilingual Schema Linker** selects Top-K relevant tables and injects **Column Value Profiles** (top sample values & date ranges) to prevent empty `WHERE` filters.
2. **Defense-in-Depth Auto-PII Masking & 3-Layer Deterministic Guardrails:**
   - **View-Level Auto-PII Discovery (`src/guardrails/pii_detector.py`):** Automatically detects sensitive columns (`email`, `phone`, `so_dien_thoai`, `cccd`, `salary`, `bank_account`, etc.) and excludes them directly inside DuckDB Views (`SELECT * EXCLUDE (...)`) so even `SELECT *` cannot leak PII.
   - **Layer 1 — 0-Token Topical & Injection Guard:** Blocks out-of-scope chitchat, prompt injection, and SQL injection before invoking any LLM.
   - **Layer 2 — `sqlglot` AST Validator:** Enforces single read-only `SELECT` / `UNION`, dynamic table allowlist, PII denylist, forbidden I/O functions (`read_parquet`, `duckdb_*`), and automatic `LIMIT` injection.
   - **Layer 3 — `EXPLAIN` Cost-Gate:** Parses DuckDB query plans to reject unfiltered full-table scans on large transactional tables.
3. **Stateful Multi-Agent LangGraph (SQL + Python Playbooks + Business Context KB + Grounded Strategy Advisor):**
   - Preserves multi-turn SQL context, pauses for HITL clarification on ambiguous KPIs, self-heals invalid SQL up to 2 retries, streams live node steps via **SSE (`/api/query/stream`)**, and caches repeated queries via a **TTL Query Cache** (`0-token`, `<5 ms`).
   - **Deterministic Python Playbooks (`src/analytics/playbooks.py`):** Automatically computes **Pareto 80/20 concentration**, **Z-Score time-series anomalies**, **OLS Trend Forecasting (3-period projection + $R^2$)**, **What-If Scenario Simulator**, **MoM Driver Analysis**, and **RFM Customer Segmentation** in Python.
   - **Business Context KB RAG (`src/context/kb_store.py`) & External Integrations (`src/integrations/`):** Supports uploading company KPI/budget documents (`.pdf`, `.docx`, `.txt`, `.md`), optional **Market Context Web Grounding** (`Google Search → Tavily → Macro Fallback`), and pushing Executive Memos directly to **Telegram** or **Slack / Teams** webhooks.
4. **Multi-Provider Hybrid Model Gateway & Specialist RLVR Post-Training (`finetune/`):** Supports `Gemini 3.5 Flash-Lite` with exponential backoff retry (`503`/`429`) and a **3-tier auto-fallback chain (`Gemini` → `Hugging Face Inference Router [Qwen3-Coder-30B-A3B / DeepSeek-R1]` → `OpenRouter`)** with automatic `<think>` tag stripping for reasoning models, A/B traffic splitting, cross-node token/cost telemetry, QLoRA SFT (`ryannguyenx-26/querylens-qwen2.5-coder-7b-lora`), and a **Multi-Preset Execution-Verified GRPO (RLVR) Trainer (`finetune/train_grpo_unsloth.py`)** supporting `Qwen3-8B`, `Snowflake/Arctic-Text2SQL-R1-7B`, and `Qwen2.5-Coder-14B` with GGUF export for local Ollama/llama.cpp serving.
5. **LLM Observability (Langfuse) & Standalone MCP Server:** Attaches **Langfuse** tracing callbacks with graceful no-op fallback. Exposes 5 guardrailed OLAP, KPI, Driver, and Analytics Playbook tools via `python -m src.mcp_server` (`FastMCP`).
6. **Unified Precision BI & Strategy Workbench UI:** Pure HTML5 / ES6 / CSS Design Tokens + **Plotly.js** 5-mode visualization, **Interactive Editable SQL Re-run (0-token)**, unified **Analysis, Executive Conclusion & Marketing Action Plan Card + `.md` Memo Export**, **Universal File & Read-Only DB Connector Hub**, **Zero-Login Cross-Device QR Sync**, and `.xlsx` Audit Export.

---

## System Architecture

```mermaid
flowchart LR
    U["User Query (Unified BI & Strategy Workbench)"] --> L1["Layer 1: 0-Token Topical & Injection Guard"]
    L1 -- Blocked --> OUT["Guardrail Rejection"]
    L1 -- Safe --> SRC["Connector Hub + BM25 Schema Linker (Auto-PII Stripped)"]
    SRC --> MR["Metric Registry & HITL Resolver"]
    MR -- Ambiguous KPI --> HITL["Pause: User Selects Metric"]
    HITL --> GEN["SQL Generator (Hybrid LLM Router)"]
    MR -- Resolved --> GEN
    GEN --> L2["Layer 2: sqlglot AST Validator (Dynamic Allowlist + PII Denylist)"]
    L2 --> L3["Layer 3: DuckDB EXPLAIN Cost-Gate"]
    L2 -- Invalid --> HEAL["Self-Healing SQL Loop (<=2 retries)"]
    L3 -- Full-Scan Blocked --> HEAL
    HEAL --> L2
    L3 -- Approved --> DB["DuckDB Read-Only OLAP (Excel / CSV / Parquet / Postgres / MySQL / SQLite)"]
    DB -- Runtime Error --> HEAL
    DB -- Rows --> PB["Deterministic Python Playbooks (Pareto / Z-Score / RFM / Driver)"]
    PB --> STRAT["Unified Conclusion & Grounded Marketing Strategy Agent"]
    STRAT --> BI["Plotly.js 5-Mode Canvas + Editable SQL + Unified Brief + .xlsx / .md Export"]
```

---

## Verified Benchmarks & Stress Test

All numbers below were measured locally via `pytest`, `scripts/eval_benchmark.py`, and `scripts/stress_test_10m.py`:

| Evaluation Suite | Metric | Measured Result |
| :--- | :--- | :--- |
| **Unit, Enterprise v2, Security, MCP, SSE & Regression Tests** (`pytest -v`) | Pass Rate | **70 / 70 (100%)** |
| **Static Lint Analysis** (`ruff check src tests scripts finetune`) | Lint Errors | **0 Errors** |
| **Adversarial Guardrails CI Gate** (`data/eval/adversarial_sql.json`) | Attack Block Rate | **10 / 10 (100.0%)** |
| **Expanded 40-Query Gold Sanity** (`data/eval/golden_queries.json`) | Median DuckDB Latency | **3.62 ms** (`40 / 40` valid) |
| **Live 40-Query Text-to-SQL Benchmark** (`Gemini 3.5 Flash-Lite`, Prompt `v1.4.0` + Metric Registry) | Strict Exact Match (`EX%`) | **39 / 40 (97.5%)** (`p50: 1.24s`, `Cost/1k: $0.0978`) |
| **Normalized TTL Query Cache Workload** (`scripts/eval_cache_workload.py`, 100 queries) | Hit Rate & Latency Drop | **63.0% Hit Rate** (`p50: 2153 ms → 0.02 ms`, `-63%` LLM cost) |
| **10,000,000-Row Stress Test** (Parquet ZSTD, 10.47 MB Detail) | Detail Full-Scan Latency | **85.62 ms** |
| **10,000,000-Row Stress Test** (2.15 KB Gold Mart) | Gold Mart Latency | **4.78 ms** (**17.9x speedup**) |

### 4-Stage Ablation Study (`golden_queries.json`, 40 Queries, Anti-Leakage Verified)

Measured via `python scripts/eval_benchmark.py --mode ablation --provider gemini --pace_sec 4.5` (with all 40 benchmark queries excluded from the Few-shot corpus to prevent data leakage):

| Pipeline Stage | Exact Match | Strict `EX%` | `p50` Latency | Est. Cost / 1k Queries | Key Empirical Finding |
| :--- | :---: | :---: | :---: | :---: | :--- |
| **1. Baseline (Zero-shot)** | `35 / 40` | `87.5%` | `1,744.1 ms` | `$0.0932` | Missed KPI denominators (`total_orders` vs `delivered_orders`) & hit raw `detail_orders` |
| **2. + Metric Registry (Production Default)** | **`39 / 40`** | **`97.5%`** | **`1,236.5 ms`** | **`$0.0978`** | **+10.0 pp accuracy, -29.1% latency** — eliminated all 4 KPI formula & table-routing errors |
| **3. + Top-3 Few-shot SQL RAG (Unfiltered)** | `34 / 40` | `85.0%` | `1,441.2 ms` | `$0.1206` | **-12.5 pp regression & +23% cost** due to few-shot extra-column pollution (`GQ-08/22/23/26`) |
| **4. + Self-Healing Loop (`<=2` retries)** | `35 / 40` | `87.5%` | `1,320.2 ms` | `$0.1210` | Recovers syntactic/guardrail errors; kept active alongside Metric Registry while Few-shot RAG is disabled by default for frontier models |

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
│       ├── golden_queries.json     # 40 ground-truth Olist BI queries for EX% benchmarking
│       ├── adversarial_sql.json    # 10 adversarial prompts & SQL injection/full-scan test cases
│       └── train_olist_sql.jsonl   # 103 Execution-Verified synthetic + self-healing training samples
├── finetune/
│   ├── build_exec_dataset.py       # Execution-guided synthetic distillation & DuckDB rejection sampling
│   ├── train_lora_qwen_coder.py    # 3-source domain-mix QLoRA (r=32) script for Kaggle T4 16GB
│   ├── train_grpo_unsloth.py       # Multi-Preset Unsloth + GRPO RLVR (Qwen3-8B / Arctic-Text2SQL-7B / 14B) + GGUF
│   ├── quantize_awq.py             # LoRA merge + AWQ 4-bit quantization
│   └── serve_vllm.sh               # On-premise vLLM OpenAI-compatible server launcher (port 8001)
├── scripts/
│   ├── ingest_olist_duckdb.py      # Raw Olist CSV -> ZSTD Detail & Gold Mart Parquet pipeline
│   ├── eval_benchmark.py           # Offline guardrail audit, 40-query live EX%, ablation & shadow_compare
│   ├── eval_cache_workload.py      # 100-query BI workload benchmark for Normalized TTL Query Cache
│   └── stress_test_10m.py          # 1M-10M row DuckDB/Parquet stress benchmark
├── src/
│   ├── config.py                   # Pydantic Settings (DuckDB, A/B Router, Langfuse) & YAML loaders
│   ├── mcp_server.py               # Standalone FastMCP Server (5 guardrailed OLAP, KPI & Playbook tools)
│   ├── observability/
│   │   └── tracing.py              # Langfuse CallbackHandler & generation span logger (graceful no-op)
│   ├── connectors/
│   │   └── manager.py              # Multi-sheet .xlsx, Google Sheets & Read-Only Postgres/MySQL/SQLite ATTACH
│   ├── db/
│   │   └── connection.py           # Unified PostgreSQL (Neon/Supabase pooler-safe) + SQLite fallback layer
│   ├── context/
│   │   └── kb_store.py             # SQL-backed BM25 RAG + .PDF/.DOCX/.TXT/.MD ingestion for company KPIs
│   ├── integrations/
│   │   ├── market_search.py        # 3-Tier Market Context Grounding (Google Search -> Tavily -> Macro Fallback)
│   │   └── notifier.py             # Telegram Bot & Slack / Teams Webhook executive report delivery
│   ├── analytics/
│   │   └── playbooks.py            # Deterministic Pareto 80/20, Z-Score, OLS Forecast, What-If Simulator & RFM
│   ├── agents/
│   │   ├── state.py                # Typed LangGraph state, SQLPlanOutput & StrategyBrief schemas
│   │   ├── llm_router.py           # ContextVar Hybrid Router (Gemini -> OpenRouter fallback / vLLM)
│   │   ├── sql_agent.py            # DuckDB SQL planner & self-healing prompt builder
│   │   ├── strategy_agent.py       # Grounded Marketing & Executive Strategy Advisor (with deterministic fallback)
│   │   └── graph.py                # Compiled LangGraph state machine (SQL + Playbooks + Strategy)
│   ├── guardrails/
│   │   ├── pii_detector.py         # Bilingual VI/EN Auto-PII column discovery engine
│   │   ├── topical_guard.py        # Layer 1: 0-token topical & injection filter
│   │   ├── ast_validator.py        # Layer 2: sqlglot AST static policy validator (dynamic allowlist + PII)
│   │   └── explain_gate.py         # Layer 3: EXPLAIN (FORMAT JSON) cost-gate
│   ├── olap/
│   │   ├── duckdb_engine.py        # Thread-safe DuckDB view manager with per-request cursors & View-Level PII Exclude
│   │   ├── schema_linker.py        # BM25 + Bilingual Schema Linker with Column Value Profiling
│   │   ├── fewshot_retriever.py    # Anti-leakage BM25 Few-shot SQL Retriever (Top-3 DuckDB examples)
│   │   ├── metric_registry.py      # Semantic alias matcher & HITL ambiguity detector
│   │   └── driver_analysis.py      # Deterministic Python MoM contribution breakdown
│   ├── api/
│   │   ├── main.py                 # FastAPI entrypoint (SqliteSaver, /api/cache/stats, slowapi, SSE, connectors)
│   │   ├── limiter.py              # Proxy-safe slowapi Rate Limiter (Cloudflare / Render / HF Spaces)
│   │   ├── schemas.py              # API Pydantic request contracts
│   │   └── services/
│   │       ├── dashboard_service.py # Dynamic KPI & sparkline hydration for Sandbox & Connected datasets
│   │       ├── query_cache.py       # Thread-safe Normalized TTL Cache with Hit Rate & saved-ms telemetry
│   │       └── upload_service.py    # Multi-format CSV/Parquet/Excel upload & Auto-PII cataloging
│   └── ui/
│       ├── index.html              # Unified BI & Strategy Workbench (Home Bento, 60/40 Canvas, Connector Hub)
│       ├── assets/logo-querylens.svg # Precision Viewfinder Lens + Signature AI Sparkle vector logo
│       ├── exporter.py             # Multi-sheet .xlsx audit workbook generator
│       ├── css/                    # Modular design tokens, components & workbench styles
│       └── js/                     # Modular ES6 client (api, store, dropdowns, Plotly charts, strategy cards)
├── tests/                          # 68 Unit, Enterprise v2, Postgres/Demo-Guard, Regression, Cache, MCP & SSE tests
├── .github/workflows/ci.yml        # GitHub Actions automated test pipeline
├── Dockerfile
├── docker-compose.yml
├── render.yaml                     # Render Free Infrastructure-as-Code Blueprint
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
