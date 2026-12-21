# QueryLens — Production Upgrade Roadmap

> File ghi chú các hạng mục nâng cấp thực chiến (chắt lọc từ kiến trúc Enterprise LLM & Agent Platform, bỏ phần hạ tầng K8s/Flink cồng kềnh) để nâng tầm `QueryLens` cho CV AI/ML Engineer.

---

## 0. Hiện trạng cốt lõi đã có trong repo
- **Agentic Workflow (`src/agents/graph.py`):** LangGraph multi-node (`node_topical_guard` → `node_metric_resolver` → `node_sql_generator` → `node_ast_and_explain` → DuckDB execution + self-healing + Python `compute_driver_breakdown`).
- **Defense-in-Depth Guardrails (`src/guardrails/`):** Topical Guard (0-token), AST Validator, EXPLAIN Cost-Gate, kết hợp `DuckDBEngine` (`memory_limit` + `cur.interrupt()` timeout).
- **Hybrid LLM Router (`src/agents/llm_router.py`):** Hỗ trợ `vllm` (on-premise), `openrouter`, và `Gemini` + auto-fallback.
- **Fine-tuning & Serving (`finetune/`):** `build_exec_dataset.py`, `train_lora_qwen_coder.py`, `quantize_awq.py`, `serve_vllm.sh`.
- **Eval & Stress Test (`scripts/`):** `eval_benchmark.py` (guardrails offline + live Execution Accuracy), `stress_test_10m.py`.

---

## 1. [Ưu tiên P0] Hoàn thiện `README.md` + Bảng Benchmark thực tế
- **Vấn đề hiện tại:** File `README.md` đang trống.
- **Cần làm:**
  - Thêm sơ đồ kiến trúc (Mermaid) thể hiện luồng LangGraph + 3 lớp Guardrails + DuckDB OLAP + vLLM/Cloud Router.
  - Chạy `scripts/eval_benchmark.py` và `scripts/stress_test_10m.py`, đưa bảng số liệu thật vào `README.md`:
    - Adversarial Guardrails Block Rate (`%`).
    - Execution Accuracy (`EX%`), Self-Healing Recovery Rate (`%`), Latency `p50/p95`.
    - Kết quả stress test trên dữ liệu lớn.

---

## 2. [Ưu tiên P1] LLM Observability & Tracing với **Langfuse**
- **Vị trí tích hợp:** `src/agents/graph.py`, `src/agents/llm_router.py`, `docker-compose.yml`.
- **Mục tiêu:** Thay vì chỉ lưu `trace_steps` dạng list string trong `AgentState`, đẩy full trace lên **Langfuse** (dùng Langfuse Cloud Free hoặc thêm service vào `docker-compose.yml`).
- **Chi tiết triển khai:**
  - Gắn `CallbackHandler` của Langfuse vào LangGraph `invoke()` / `astream()`.
  - Ghi nhận span cho từng bước: `topical_guard`, `metric_resolver`, `sql_generator`, `ast_and_explain`, `duckdb_execute`, `sql_healer`.
  - Log `model_name`, `provider`, `input_tokens`, `output_tokens`, `cost_usd`, `retry_count`, và `prompt_version`.
- **Tiêu chí hoàn thành:** Chụp được 1–2 ảnh màn hình trace đầy đủ của 1 câu hỏi có self-healing đưa vào `README.md`.

---

## 3. [Ưu tiên P1] Nâng cấp `llm_router.py` sang **A/B Routing & Shadow Evaluation**
- **Vị trí tích hợp:** `src/agents/llm_router.py`, `scripts/eval_benchmark.py`.
- **Mục tiêu:** Nâng cấp router từ chỉ làm *failover* sang **Model Gateway có A/B Routing & Shadow Mode** để chứng minh giá trị kinh tế của model fine-tune local (`finetune/train_lora_qwen_coder.py` + `quantize_awq.py` + `serve_vllm.sh`).
- **Chi tiết triển khai:**
  - Thêm chế độ `shadow_compare` trong `eval_benchmark.py` (hoặc `llm_router.py`) để chạy song song **Qwen-Coder LoRA/AWQ (vLLM)** và **Cloud LLM (Gemini / OpenRouter)** trên cùng tập `data/eval/golden_queries.json`.
  - Xuất báo cáo so sánh 3 chiều:
    - **Execution Accuracy (`EX%`)**
    - **Latency (`p50` / `p95` ms)**
    - **Estimated Cost per 1,000 queries (`$`)**
- **Giá trị CV:** Chứng minh rõ bài toán *Cost vs. Quality trade-off* — lý do thực tế doanh nghiệp cần fine-tune model nhỏ thay vì gọi Cloud API mãi.

---

## 4. [Ưu tiên P1] Đóng gói OLAP Tools thành **MCP Server** chuẩn
- **Vị trí đề xuất:** Tạo module mới `src/mcp_server.py` (dùng `fastmcp`).
- **Mục tiêu:** Tách lớp truy cập dữ liệu DuckDB & Metric Registry thành **Model Context Protocol (MCP) Server** độc lập, đúng chuẩn kiến trúc Agentic hiện đại.
- **Các tool expose qua MCP:**
  - `list_tables_and_schema()`: Trả schema an toàn từ `configs/schema_policy.yaml` & DuckDB views.
  - `resolve_kpi_metric(query)`: Tra cứu định nghĩa KPI từ `src/olap/metric_registry.py`.
  - `run_safe_olap_query(sql)`: Chạy qua `validate_sql_ast` → `check_explain_cost_gate` → `DuckDBEngine.execute_safe()`.
  - `run_driver_breakdown()`: Gọi `src/olap/driver_analysis.py`.
- **Tiêu chí hoàn thành:** Chạy được độc lập (`python -m src.mcp_server`) và kết nối test được từ MCP client (hoặc LangGraph MCP adapter).

---

## 5. [Ưu tiên P2] **CI/CD Evaluation Gate** (Regression Guard)
- **Vị trí tích hợp:** `.github/workflows/ci.yml`, `scripts/eval_benchmark.py`.
- **Mục tiêu:** Biến `eval_benchmark.py --mode guardrails` thành cổng kiểm soát chất lượng tự động (0-token, chạy nhanh trên GitHub Actions).
- **Chi tiết triển khai:**
  - Trong `ci.yml`, sau `pytest`, chạy `python scripts/eval_benchmark.py --mode guardrails`.
  - Tự động **fail CI** nếu:
    - Adversarial Block Rate `< 100%`.
    - Gold SQL Sanity Pass Rate `< 100%`.
  - *(Tùy chọn)* Thêm Prompt Version tag cho prompt trong `src/agents/sql_agent.py` để dễ đối chiếu khi benchmark thay đổi.

---

## Checklist thứ tự thực hiện gợi ý
- [x] **Bước 1:** Chạy `eval_benchmark.py` (cả `guardrails` và `full`), chốt số liệu (`EX% = 90.0%`, `Guardrails = 100%`, `DuckDB Gold = 3.83 ms`) & cập nhật hoàn chỉnh `README.md`.
- [x] **Bước 2:** Gắn **Langfuse Tracing** (`src/observability/tracing.py`) vào `src/api/main.py` & `src/agents/llm_router.py`.
- [x] **Bước 3:** Thêm **A/B Routing & Shadow Compare** (`--mode shadow_compare`) vào `src/agents/llm_router.py` & `scripts/eval_benchmark.py`.
- [x] **Bước 4:** Thêm `src/mcp_server.py` (FastMCP) expose 4 OLAP/Metric tools qua MCP + unit tests.
- [x] **Bước 5:** Thêm **Guardrails Eval Gate (`--strict`)** vào `.github/workflows/ci.yml` + `PROMPT_VERSION = "v1.2.0"`.
