# CredResolve — End-to-End AI Sales Agent & Automated BI Platform

An end-to-end, production-structured **AI Sales Agent** built for **CredResolve** (*Credhas Technology Pvt. Ltd.*), India's AI-native debt collection and loan resolution operating system for Banks, NBFCs, Fintech Lenders, and ARCs.

## What It Delivers
- **End-to-End Conversational AI Sales Agent (`Maya`)**: Free-form multi-turn sales conversations across Web Chat, WhatsApp, and Email with persistent cross-session lead memory, dynamic OpenAI routing (`gpt-4o-mini` + `gpt-4o`), and real tool calling (Pricing/ROI calculator, Demo/Pilot booking, Deal Desk escalation, Opt-Out enforcement).
- **Hybrid RAG Knowledge Base**: `text-embedding-3-small` + local TF-IDF over `backend/app/data/knowledge_base.json` with zero-downtime hot-reload (`POST /api/kb/reload`).
- **Autonomous Follow-Up Engine**: Independently decides who needs follow-up, optimal channel & timing (4h/24h/48h), context carry-forward, stop-pursuit limits (max 3 touches), human AE escalation, and strict DND/opt-out suppression.
- **Automated Reporting & Business Intelligence**: Real-time dashboard + auto-generated Daily Management Reports (Markdown + JSON saved to `reports/` and optional Slack/Teams webhook delivery) with pattern detection and actionable recommendations.
- **AI Evaluation Harness & Chaos Lab**: 8-dimension automated evaluation suite + live fault-injection toggles to simulate OpenAI LLM outages and external CRM API failures with graceful recovery.
- **All 7 Mandatory Demo Scenarios**: Interactive 1-click runners in the UI and API.

## Quickstart (Local)

```bash
# 1. Configure environment (optional: add OPENAI_API_KEY for live GPT-4o-mini/GPT-4o; works out-of-the-box in Resilient Fallback Mode without a key)
cp .env.example .env

# 2. Install backend dependencies
pip install -r backend/requirements.txt

# 3. Start the full-stack server (API + React Sales & BI Console)
uvicorn backend.app.main:app --host 0.0.0.0 --port 8000 --reload
```

Open **http://localhost:8000** for the interactive Sales & BI Console, and **http://localhost:8000/docs** for the Swagger OpenAPI explorer.

## Running Automated Tests, Edge-Case Scenarios & Benchmarks
All chaos/fault-injection checks, the 7 mandatory edge-case scenarios, and the 8-dimension AI evaluation harness run via automated backend suites rather than cluttering the live customer/sales UI:

```bash
# Run automated pytest verification suite
pytest backend/tests/test_end_to_end.py -v

# Seed all 7 mandatory scenarios, run 8-dimension evals, and regenerate the daily report
python -m scripts.run_demo_and_evals
```

## Configuration & Live Updates
- **Secrets Management**: Configure `OPENAI_API_KEY` strictly on the server via `.env` or cloud secret manager (never exposed in the frontend UI).
- **Zero-Downtime Knowledge Base Reload**: Edit `backend/app/data/knowledge_base.json` and call `POST /api/kb/reload`.

## 1-Click Cloud Deployment
Includes `Dockerfile` and `render.yaml` ready for Render, Railway, or Fly.io:
```bash
docker build -t credresolve-ai-sales-agent .
docker run -p 8000:8000 -e OPENAI_API_KEY=sk-... credresolve-ai-sales-agent
```

## Documentation Deliverables
1. [Business Understanding](docs/01_business_understanding.md)
2. [System Architecture](docs/02_system_architecture.md)
3. [Model Selection & Benchmarks](docs/03_model_selection_and_benchmarks.md)
4. [AI Evaluation Framework & Results](docs/04_evaluation_framework_and_results.md)
5. [Estimated Unit Economics](docs/05_unit_economics.md)
6. [Known Limitations & Roadmap](docs/06_limitations_and_roadmap.md)
7. [Sample Automated Daily Management Report](reports/sample_daily_management_report.md)
