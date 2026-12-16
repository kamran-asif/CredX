# 4. AI Evaluation Framework, Reliability & Continuous Improvement

## 4.1 10-Dimension Evaluation Matrix

| # | Dimension | Measurement Method | Target SLA | Implementation in Repo |
|---|---|---|---|---|
| 1 | **Product Knowledge Accuracy** | Automated keyword + factual grounding checks against `knowledge_base.json` | ≥ 98% | `eval_01_product_knowledge` |
| 2 | **Conversation Quality** | Multi-turn coherence, returning-user recall, contradiction clarification | ≥ 90% | `eval_05_contradiction_detection` + Scenario 4 |
| 3 | **Lead Qualification Accuracy** | BANT score alignment with volume/bucket/intent ground truth | ≥ 90% | `nlu_and_scoring.py` unit & eval checks |
| 4 | **Objection-Handling Effectiveness** | Grounded competitor differentiation without disparagement + pilot pivot | ≥ 92% | `eval_04_competitor_objection` |
| 5 | **Conversion Rate** | % of qualified leads completing demo/pilot booking | ≥ 25% | Live BI funnel (`reporting_service.py`) |
| 6 | **Hallucination Rate** | Prohibited claims / ungrounded prices / unauthorized discounts | < 1% (0% on policy) | `eval_02`, `eval_03`, `must_not_contain` assertions |
| 7 | **Task Completion Rate** | Successful end-to-end tool execution (`book_demo_or_pilot`, `record_opt_out`, `request_deal_desk_escalation`) | ≥ 98% | `eval_06`, `eval_07` |
| 8 | **Cost per Interaction & Conversion** | Exact token telemetry × OpenAI pricing per message & per booked conversion | < \$0.02/turn, < \$1.00/demo | `Message.cost_usd` + BI dashboard |
| 9 | **Failure Recovery** | Successful response + local booking queue under injected LLM & CRM outages | 100% zero-crash | `eval_08_failure_recovery` + Chaos Lab |
| 10 | **Customer Experience** | Sentiment trajectory, P95 latency (<2.5s), zero post-opt-out messages | 0 DND breaches | `Message.sentiment_score`, `latency_ms`, `AuditFlag` |

## 4.2 How the System Identifies Incorrect AI Behaviour & Improves Over Time
1. **Real-Time Guardrail Interception**:
   - Every turn runs deterministic pre-checks (Opt-Out/DND, >10% discount detection, volume/bucket contradiction detection) and post-checks (verifying `request_deal_desk_escalation` fired on unauthorized discounts).
2. **Automated Audit Flagging (`audit_flags` Table)**:
   - Any anomaly (`unauthorized_discount_blocked`, `llm_api_failure_recovery`, `external_api_failure_recovery`, `contradictory_input`, `opt_out_compliance`) is automatically persisted with severity and lead/message reference.
3. **Closed-Loop Improvement Workflow**:
   - Daily Management Reports automatically surface top unresolved objections, fallback spikes, and lost-sale reasons.
   - Engineers/Ops update `backend/app/data/knowledge_base.json` (and hot-reload via `POST /api/kb/reload`) or refine `SYSTEM_PROMPT`, then re-run `POST /api/evals/run` as a CI regression gate before deploying changes.
