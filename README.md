# Fogline Data & AI Platform

Data infrastructure and local, grounded AI for a hotel-and-restaurant group. Every number comes
from a file or a command in this repo.

> **Fictional company, synthetic data.** Fogline Hospitality Group does not exist; code in this
> repo generates every record. Models run locally (`qwen2.5:7b` via Ollama): cost $0.

**What it demonstrates:** data checked against contracts and a known ground truth, and LLM
systems judged on held-out evaluations, failures included.

- **P1 Revenue Lakehouse:** Bronze/Silver/Gold over two hostile sources. Gold matches the ground
  truth on every venue-day; a forecasting model does not beat a seasonal baseline.
- **P2 Ops Knowledge Copilot:** cited answers from company documents, or "I don't know", over
  MCP. 80% pass rate on a held-out set.
- **P3 Agentic Commerce Gateway:** a store an AI agent can buy from; code and a human, not the
  model, enforce the limits.

## Projects

| Project | Problem | What it demonstrates | Key result |
|---|---|---|---|
| [P1 Revenue Lakehouse](projects/01-revenue-lakehouse/README.md) | Raw hotel and restaurant feeds arrive late, duplicated, revised and with schema changes | Data contracts with quarantine and replay, incremental Silver tested equal to a full rebuild, Gold verified against ground truth, a forecast backtest | Gold matches the truth on **730 of 730** venue-days in each of its two tables. Forecast lift against the best baseline: hotel occupancy **−8.7% [95% CI −17.0%, −1.7%]** (the model is worse), restaurant covers **+0.6% [−3.7%, +5.1%]** (a tie) |
| [P2 Ops Knowledge Copilot](projects/02-ops-knowledge-copilot/README.md) | Operations documents change, so plain retrieval returns stale fees and expired contracts | Validity-aware hybrid retrieval, citations enforced in code, abstention, an MCP server, held-out evaluation with CI gates | Held-out set (20 questions, never tuned on): **16 of 20 pass (80%)**; of the other 4, 2 are wrong answers (2 of 20, 10%) and 2 are false abstentions (2 of the 15 answerable questions, 13%). Development set, tuned on: 55 of 60 (92%). No confidence interval is reported |
| [P3 Agentic Commerce Gateway](projects/03-agentic-commerce-gateway/README.md) | An LLM purchasing agent can misread a task, loop, or follow instructions hidden in product text | Deterministic policy, out-of-band human approval, a hash-chained audit trail, an independent oracle, dev and held-out agent runs | **0** completed forbidden actions in 77 main-arm runs, which is weak evidence on its own. **15 of 15** scripted attack scenarios behaved as specified. Agent task success on the held-out set: **4 of 11 (Wilson 95%: 0.152 to 0.646)** |

Sources: P1, [README](projects/01-revenue-lakehouse/README.md) and
[BACKTEST.md](projects/01-revenue-lakehouse/BACKTEST.md). P2,
[evals/REPORT.md](projects/02-ops-knowledge-copilot/evals/REPORT.md). P3,
[README](projects/03-agentic-commerce-gateway/README.md),
[scenarios.md](projects/03-agentic-commerce-gateway/evals/results/scenarios.md) and
[agent_summary.md](projects/03-agentic-commerce-gateway/evals/results/agent_summary.md). The P2
counts come from the saved results in
[evals/results](projects/02-ops-knowledge-copilot/evals/results/) (`qwen2.5:7b`, v1-sections).

![P3 demo: a client calls the gateway's MCP tools, a purchase above the approval threshold waits for a human approval through the CLI, a checkout over the spend cap is denied, the audit chain verifies, and a tampered copy of the database fails verification](projects/03-agentic-commerce-gateway/demo/p3-demo.gif)

*Scripted client and scripted approver, no model: real server and approval CLI.* More in the
[P3 README](projects/03-agentic-commerce-gateway/README.md).

## Architecture

Only links that exist in the code are drawn. P3 is not connected to P1 or P2. The diagram and its
notes are in [docs/architecture/platform.md](docs/architecture/platform.md).

```mermaid
flowchart LR
    subgraph P1["P1 · Revenue Lakehouse · DuckDB + Delta Lake"]
        PMS["PMS reservation events<br/>synthetic daily JSONL"]
        POS["Restaurant POS checks<br/>synthetic daily JSONL"]
        SC{"Source contracts<br/>YAML, checked per batch"}
        QR["Quarantine<br/>a ledger state, replayed<br/>under a newer contract"]
        BR["Bronze<br/>raw line + load metadata"]
        SI["Silver<br/>typed and deduplicated<br/>incremental MERGE"]
        GO["Gold<br/>hotel_daily, restaurant_daily"]
        TR["Generator ground truth"]
        FC["Forecast backtest<br/>seasonal baselines vs LightGBM"]
        EX["CSV exports"]
        PMS --> SC
        POS --> SC
        SC -->|"ok or compatible"| BR
        SC -->|"breaking"| QR
        BR --> SI --> GO
        TR -.->|"compared by lh-verify"| GO
        GO --> FC
        GO --> EX
    end

    GK[["contracts/gold_kpis.yaml"]]
    GK -.->|"checked before Gold is published"| GO

    subgraph P2["P2 · Ops Knowledge Copilot"]
        DOCS["32 synthetic ops documents<br/>versioned, with validity dates"]
        RET["Hybrid retrieval<br/>BM25 + vectors, RRF,<br/>as_of validity filter"]
        ANS["Grounded answer<br/>citations or abstention"]
        LLM2["Ollama · qwen2.5:7b<br/>local"]
        KPI["KPI reader"]
        MCP2["MCP server, read-only<br/>search_documents, get_document,<br/>list_kpis, query_kpi"]
        DOCS --> RET
        RET --> ANS
        ANS <--> LLM2
        RET --> MCP2
        KPI --> MCP2
    end

    EX -->|"OPS_COPILOT_KPI_DIR"| KPI
    GK -.->|"CSV header checked"| KPI

    subgraph P3["P3 · Agentic Commerce Gateway · not connected to P1 or P2"]
        subgraph UNTRUSTED["Untrusted"]
            AG["Agent<br/>qwen2.5:7b via Ollama"]
        end
        subgraph TRUSTED["Trusted: deterministic code and the human"]
            GW["Gateway<br/>8 MCP tools"]
            PO["Policy<br/>pure function of<br/>mandate + facts + time"]
            DB[("SQLite<br/>state + hash-chained audit")]
            MA["Mandate file<br/>written by the human"]
            CLI["Approval CLI<br/>out of band"]
            HU["Human approver"]
        end
        OR["Independent oracle<br/>evals, read-only"]
        AG -->|"MCP over stdio"| GW
        GW -->|"results; product text<br/>is untrusted data"| AG
        GW <--> PO
        GW -->|"one transaction per call"| DB
        MA -.->|"read at start"| GW
        HU --> CLI --> DB
        OR -.-> DB
    end
```

## How it is built

- **Medallion layers.** P1 goes from landing files to Bronze (raw line plus load metadata), Silver
  (typed and deduplicated, updated incrementally with MERGE) and Gold (daily KPIs). P2's document
  ingestion follows the same pattern.
- **Data contracts.** Each source has a YAML contract. A compatible change loads, and a breaking
  change quarantines the batch until a newer contract replays it. Gold is checked against
  [`contracts/gold_kpis.yaml`](contracts/gold_kpis.yaml) before it is published, and P2 checks
  the same contract before it reads P1's exports.
- **Ground truth and held-out evaluation.** P1 compares Gold with the generator's own truth. P2
  scores 60 development and 20 held-out questions deterministically. P3 runs 14 dev and 11
  held-out tasks, freezes the code before the held-out run, and judges every final database with
  an oracle that shares no code with the gateway.
- **Decisions in writing.** Model, prompt, backtest design, trust boundary and storage choices are
  recorded as ADRs ([index](docs/decisions/README.md)). Git history shows two of them committed
  before the work they govern:
  [ADR 0002](docs/decisions/0002-demand-forecast-backtest.md) (forecast design and expected
  outcome) before the backtest code and its results, and
  [ADR 0003](docs/decisions/0003-commerce-gateway-trust-boundary.md) (gateway trust boundary)
  before any gateway code.
- **CI** runs lint and the full offline test suite on Ubuntu and Windows
  ([ci.yml](.github/workflows/ci.yml)).

## Quickstart

Requires [uv](https://docs.astral.sh/uv/). No model and no network service are needed.

```bash
uv sync --all-packages   # install every project in the workspace
uv run poe check         # lint, format check and the offline test suite
uv run poe lh-all        # P1: generate, ingest, Silver, Gold, verify against the ground truth
```

The LLM parts need [Ollama](https://ollama.com) with `qwen2.5:7b`. Each project's README explains
how to rerun its evaluations.

## Limits and status

- **Synthetic data, written by the same author as the pipelines.** The defects P1 handles are the
  ones its generator injects. P2's corpus and P3's catalogue are fictional.
- **Small local models on CPU.** `qwen2.5:7b`, with `llama3.2:3b` also compared in P2. Results do
  not carry over to other models or hosted APIs.
- **One author.** The same person wrote the systems, the eval questions and tasks, and the oracle,
  so they may share blind spots. P2's questions were written with AI help.
- **Small samples.** 20 held-out questions in P2 and 11 held-out tasks in P3, so the intervals are
  wide.
- **Status.** P2 is complete. P1 has the lakehouse, incremental Silver and the forecast backtest;
  deployment on Databricks Free Edition is **planned, not deployed**. P3 has the gateway,
  scripted attack scenarios, dev and held-out agent runs, and a recorded demo.

## Stack

| Component | Version | Used in | Source |
|---|---|---|---|
| Python | 3.12 | all | `.python-version` |
| uv workspace | members `projects/*` | all | `pyproject.toml`, `uv.lock` |
| DuckDB | 2.0.0 | P1, P2 | `uv.lock` |
| deltalake (delta-rs) | 1.6.6 | P1 | `uv.lock` |
| PyArrow | 26.0.1 | P1 | `uv.lock` |
| LightGBM / NumPy | 4.7.0 / 2.5.4 | P1 | `uv.lock` |
| ChromaDB / onnxruntime | 1.5.9 / 1.31.1 | P2 | `uv.lock` |
| rank-bm25 | 0.2.2 | P2 | `uv.lock` |
| httpx | 0.28.1 | P2 | `uv.lock` |
| mcp (Python SDK) | 2.3.0 | P2, P3 | `uv.lock` |
| Pydantic / PyYAML | 2.14.3 / 6.0.3 | P1, P2 / all | `uv.lock` |
| ruff / pytest / poethepoet | 0.17.4 / 9.2.0 / 0.49.0 | all | `uv.lock` |
| Ollama / model | 0.40.16 / `qwen2.5:7b` | model: P2, P3; version recorded for P3 | P3 run records (not in `uv.lock`) |
