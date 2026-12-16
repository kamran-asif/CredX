# 5. Estimated Unit Economics

## 5.1 Token & API Cost Model (Hybrid Routed OpenAI Stack)
Assumptions for an average B2B sales conversation (**6 turns**, ~1,100 input tokens/turn including system prompt + lead memory + 4 RAG chunks, ~220 output tokens/turn; 75% `gpt-4o-mini`, 25% `gpt-4o`, plus 1 embedding call/turn):

| Cost Component | Unit Rate (USD) | Per Turn | Per 6-Turn Conversation | Per 1,000 Leads |
|---|---|---|---|---|
| `gpt-4o-mini` (75% of turns) | \$0.15/1M in, \$0.60/1M out | \$0.00022 | \$0.0013 | \$1.32 |
| `gpt-4o` (25% complex turns) | \$2.50/1M in, \$10.00/1M out | \$0.00124 | \$0.0074 | \$7.42 |
| `text-embedding-3-small` | \$0.02/1M tokens | \$0.00001 | \$0.0001 | \$0.06 |
| Autonomous Follow-ups (~2 msgs/lead) | WhatsApp Business API (~₹0.55/msg) | — | \$0.013 | \$13.00 |
| Cloud Hosting (Render/AWS + Postgres) | ~\$50/month amortized | — | \$0.050 | \$50.00 |
| **Total Blended Variable + Infra Cost** | — | — | **~\$0.072 (~₹6.10)** | **~\$71.80 (~₹6,050)** |

## 5.2 Cost per Conversion vs. Human BDR/SDR Baseline (India B2B SaaS)
Assuming a realistic **12% lead-to-booked-demo/pilot conversion rate** (120 booked demos per 1,000 inbound/outbound leads):

| Metric | Human SDR Team (India) | CredResolve AI Sales Agent | Delta |
|---|---|---|---|
| Monthly Fixed + Variable Cost (1,000 leads/mo) | ₹1,80,000 (2 SDRs + CRM dialer) | ~₹6,050 (LLM + WhatsApp + Infra) | **-96.6%** |
| Speed-to-Lead SLA | 4–12 business hours | **< 2 seconds (24×7)** | **Instant** |
| Cost per Engaged Lead | ₹180 | **₹6.10** | **-96.6%** |
| Cost per Booked Demo / Pilot (at 12% conv.) | ₹1,500 | **₹50.40 (\$0.60)** | **-96.6%** |
| Estimated ACV per Closed Deal (Scale Plan) | ₹50,00,000+ | ₹50,00,000+ | — |
| **CAC Payback on AI Sales Ops** | — | **< 1 closed deal pays for 800+ months of AI ops** | **> 500× ROI** |
