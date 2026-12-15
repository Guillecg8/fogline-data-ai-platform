# Platform architecture

One diagram of the three projects and the only links between them that exist in the code. P1
and P2 share the Gold KPI contract (`contracts/gold_kpis.yaml`) and P2 can read P1's CSV exports.
P3 imports nothing from P1 or P2 and reads none of their data, so it is drawn on its own.
All data is synthetic and every model runs locally.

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

## Reading the diagram

- **P1.** Each daily batch is checked against its source contract. A breaking change quarantines
  the whole batch, and a newer contract replays it. Silver is updated incrementally and tested to
  equal a full rebuild. Gold is validated against `contracts/gold_kpis.yaml` before it is
  published, and `lh-verify` compares it with the generator's ground truth.
  Details: [ADR 0008](../decisions/0008-lakehouse-ingestion-and-incremental-silver.md),
  [ADR 0002](../decisions/0002-demand-forecast-backtest.md).
- **P1 to P2.** P1 exports Gold as CSV. With `OPS_COPILOT_KPI_DIR` pointing at that folder
  (`uv run poe mcp-lakehouse`), P2's KPI tools read those exports instead of P2's own synthetic
  sample, after checking the header against the same contract. That is the only runtime link
  between projects.
- **P2.** Retrieval filters by validity date, the copilot cites sources or abstains, and the MCP
  server exposes documents and KPIs read-only.
  Details: [ADR 0001](../decisions/0001-model-prompt-and-retrieval.md).
- **P3.** The trust boundary separates the agent from everything that decides. The agent only
  reaches the gateway's 8 tools. Limits come from a mandate the human writes, decisions come from
  a pure policy function, and approvals go through a CLI the agent cannot reach.
  Details: [ADR 0003](../decisions/0003-commerce-gateway-trust-boundary.md) to
  [ADR 0007](../decisions/0007-agent-runs.md).
- **Not shown, because it does not exist:** any Databricks deployment. It is planned for P1 and
  has not been built.
