# 2. System Architecture

## 2.1 High-Level Architecture Diagram

```mermaid
flowchart LR
    subgraph Channels["Customer Channels"]
        WC["Web Chat Console"]
        WA["WhatsApp / Email Simulator"]
        API["Inbound Lead Webhook API"]
    end

    subgraph AgentCore["CredResolve AI Sales Agent (FastAPI)"]
        GATE["Opt-Out & Consent Gate"]
        NLU["NLU, Intent, Sentiment & Contradiction Detector"]
        RAG["Hybrid RAG (text-embedding-3-small + TF-IDF)"]
        ROUTER["Dynamic Model Router (gpt-4o-mini / gpt-4o)"]
        FB["Circuit Breaker & Resilient Fallback Engine"]
        TOOLS["Sales Tools (Pricing/ROI, Demo/Pilot Booking, Deal Desk, Opt-Out)"]
    end

    subgraph Data["Persistence & Knowledge"]
        DB[("SQLite / Postgres Relational Store")]
        KB["Hot-Reloadable knowledge_base.json"]
    end

    subgraph Autonomy["Autonomous Operations"]
        FU["Autonomous Follow-Up Scheduler"]
        BI["Automated BI & Daily Report Generator"]
        EVAL["8-Dimension AI Eval & Audit Loop"]
    end

    WC & WA & API --> GATE
    GATE --> NLU --> RAG
    KB --> RAG
    RAG --> ROUTER
    ROUTER <--> TOOLS
    ROUTER -. "API Error / Timeout" .-> FB
    FB <--> TOOLS
    TOOLS <--> DB
    NLU --> DB
    DB --> FU
    DB --> BI
    DB --> EVAL
```

## 2.2 Core Components
1. **API & Serving Layer (`backend/app/main.py`, `backend/app/api/routes.py`)**:
   - FastAPI REST service exposing lead ingestion, multi-channel chat, autonomous follow-up triggers, BI analytics, daily report generation, evaluation harness, chaos fault toggles, and hot-reloadable KB endpoints.
   - Serves the interactive React 18 Sales & BI Console directly at `/` with zero build bloat.
2. **Conversational Sales Agent (`backend/app/services/sales_agent.py`)**:
   - Maintains persistent multi-turn and cross-session memory per lead (`Lead.summary`, extracted volume/buckets/vendor/objections, and last 12 messages).
   - Executes OpenAI function calling (`search_knowledge_base`, `calculate_roi_and_pricing`, `book_demo_or_pilot`, `request_deal_desk_escalation`, `record_opt_out`).
   - Enforces hard pre- and post-generation guardrails (opt-out short-circuit, 10% discount cap, contradiction flagging).
3. **Hybrid RAG Engine (`backend/app/services/rag_service.py`)**:
   - Indexes `backend/app/data/knowledge_base.json` using OpenAI `text-embedding-3-small` combined with local TF-IDF (`0.75 * semantic + 0.25 * lexical`).
   - Hot-reloadable via `POST /api/kb/reload` for instant product/pricing updates without downtime.
4. **Resilience & Failure Recovery (`RuntimeFaultConfig`)**:
   - **LLM Outage**: Intercepted via circuit breaker; seamlessly degrades to the KB-grounded Resilient Fallback Engine that still executes real pricing/booking/opt-out tools and logs an `AuditFlag`.
   - **External CRM Outage**: Booking tool catches CRM failure, queues the reservation locally with `status="pending_crm_sync"`, notifies the prospect cleanly, and logs a retry flag.
5. **Autonomous Follow-Up Engine (`backend/app/services/followup_engine.py`)**:
   - Runs periodically in FastAPI's asyncio lifespan loop (and on-demand via API/UI).
   - Evaluates lead stage, score, consent/opt-out, touch count (`MAX_FOLLOWUP_ATTEMPTS = 3`), and escalation flags to choose timing (4h / 24h / 48h), channel (WhatsApp / Email / Human AE), or stop-pursuit.
6. **Automated BI & Reporting Layer (`backend/app/services/reporting_service.py`)**:
   - Aggregates all 10 required business intelligence dimensions and generates daily Markdown + JSON executive reports saved to `reports/` and optionally pushed to Slack/Teams webhooks.
