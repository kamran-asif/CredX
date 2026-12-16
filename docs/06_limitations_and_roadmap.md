# 6. Known Limitations & Production Improvement Roadmap

## 6.1 Known Limitations
1. **Simulated External Channels & CRM**: WhatsApp, Email, and Calendar/CRM booking sync are currently persisted in SQLite with a simulated fault-injection layer rather than live Meta Cloud API, SendGrid, and HubSpot/Salesforce OAuth tokens (per assignment safety rule against unsolicited external communication).
2. **Heuristic Lead Scoring Cold-Start**: Lead qualification (0–100) and conversion probability currently use an explainable weighted BANT + logistic calibration rather than a model trained on historical closed-won/closed-lost CredResolve CRM deals.
3. **Single-Node SQLite & In-Memory Scheduler**: Ideal for rapid demo/deployment, but horizontal scaling across multiple containers requires migrating `DATABASE_URL` to PostgreSQL + `pgvector` and moving the follow-up scheduler to Celery/Redis or Temporal.
4. **Deterministic Fallback Fluency**: When OpenAI is unreachable or `OPENAI_API_KEY` is unset, the KB-grounded fallback engine maintains 100% policy/tool reliability, though its prose is more structured than live `gpt-4o` dialogue.
5. **Voice Channel (STT/TTS)**: This release focuses on multi-channel text (Web Chat, WhatsApp, Email) while pitching CredResolve's Voice AI; real-time bidirectional sales voice calls (Deepgram STT + ElevenLabs/Cartesia TTS) are the next phase.

## 6.2 Prioritized Production Roadmap
- **Phase 1 (Weeks 1–2): Live Integrations** — Connect WhatsApp Business API (Gupshup/Twilio), HubSpot/Salesforce bi-directional webhooks, Google Calendar/Calendly booking links, and Slack daily report delivery.
- **Phase 2 (Weeks 3–4): Multi-Region LLM Failover & pgvector** — Add automatic primary-to-secondary failover (`OpenAI` -> `Azure OpenAI` -> `Anthropic` -> `Resilient Fallback`) and migrate SQLite to Postgres + `pgvector`.
- **Phase 3 (Month 2): ML Conversion Model & LLM-as-a-Judge** — Train LightGBM/XGBoost conversion propensity on actual CRM outcomes and run asynchronous `gpt-4o` LLM-as-a-Judge audits on 100% of production conversations.
- **Phase 4 (Month 3): Live Outbound/Inbound Voice Sales Agent** — Integrate sub-600ms streaming Voice AI (Whisper/Deepgram + `gpt-4o-mini` + Cartesia/ElevenLabs) for live Hindi/Hinglish/English B2B qualification calls.
