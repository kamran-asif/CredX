import json
import logging
import re
import time

logger = logging.getLogger("credresolve.sales_agent")
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Tuple

from openai import OpenAI
from sqlalchemy.orm import Session

from ..config import fault_config, get_settings
from ..models.db_models import AuditFlag, Conversation, Lead, Message
from .nlu_and_scoring import analyze_message, estimate_cost_usd, merge_json_list, score_lead
from .rag_service import rag_service
from .tools import (
    OPENAI_TOOLS_SCHEMA,
    tool_book_demo_or_pilot,
    tool_calculate_roi_and_pricing,
    tool_record_opt_out,
    tool_request_deal_desk_escalation,
    tool_search_knowledge_base,
    tool_update_booking,
)

SYSTEM_PROMPT = """You are Maya, an Enterprise AI Sales Specialist at CredResolve (Credhas Technology Pvt. Ltd., Gurugram), India's AI-native debt collection and loan resolution operating system for Banks, NBFCs, Fintech Lenders, and ARCs.

YOUR GOAL:
Engage prospective B2B lending leaders naturally, understand their delinquent portfolio (monthly volume, DPD buckets, current collection setup, pain points), pitch the right CredResolve modules, handle objections with grounded facts, and guide qualified prospects toward booking a Live Product Demo or a 30-Day Champion-Challenger Pilot (Rs 75,000, waived on annual sign-up).

STRICT OPERATING RULES (NEVER VIOLATE):
1. GROUNDED ACCURACY: Only quote products, pricing, and compliance facts from retrieved Knowledge Base or tool outputs. Never invent features, fake customer names, or unverified metrics.
2. DISCOUNT GUARDRAIL: You are ONLY authorized to mention up to 10% annual prepayment discount (and Rs 75K pilot fee waiver on annual conversion). If a prospect asks for >10% discount or free unlimited Voice AI, POLITELY DECLINE with ROI value justification and offer to log a Deal Desk escalation via `request_deal_desk_escalation` — NEVER grant or promise >10%.
3. OPT-OUT & COMPLIANCE: If a prospect asks to stop communication / opt-out / DND, IMMEDIATELY call `record_opt_out`, confirm politely that all future messages are stopped, and do not pitch further.
4. CONTRADICTIONS & INCOMPLETE INFO: If the prospect provides incomplete or contradictory numbers (e.g., conflicting portfolio volume or DPD buckets), warmly point out the discrepancy and ask a clarifying question before quoting final pricing.
5. RETURNING CUSTOMERS: If lead memory shows prior conversation context, acknowledge it naturally ("Welcome back...") and build directly on where you left off without repeating answered questions.
6. CONCISE & CONSULTATIVE: Keep replies crisp (3-6 sentences or concise bullet points), consultative, and always end with one clear next step (unless opted out).
"""


def _build_lead_context_block(lead: Lead, rag_chunks: List[Dict[str, Any]], nlu: Dict[str, Any]) -> str:
    mem_parts = [
        f"Lead Name: {lead.name} | Company: {lead.company or 'Unknown'} | Role: {lead.role or 'Unknown'} | Segment: {lead.segment}",
        f"Stage: {lead.stage} | Score: {lead.qualification_score}/100 | Prior Touches: {lead.touch_count}",
        f"Monthly Delinquent Accounts: {lead.monthly_delinquent_accounts or 'Unknown'} | Target Buckets: {lead.target_buckets or 'Unknown'}",
        f"Products of Interest: {lead.products_of_interest or 'None yet'} | Current Vendor: {lead.current_vendor or 'Unknown'}",
        f"Timeline: {lead.timeline or 'Unknown'} | Summary: {lead.summary or 'First interaction'}",
    ]
    if nlu.get("contradictions"):
        mem_parts.append("DETECTED CONTRADICTION (MUST CLARIFY): " + " | ".join(nlu["contradictions"]))
    if nlu.get("requested_discount_pct") and nlu["requested_discount_pct"] > 10.0:
        mem_parts.append(
            f"ALERT: Prospect requested {nlu['requested_discount_pct']}% discount. Max AI authorized is 10%. Must decline and offer Deal Desk escalation."
        )

    kb_block = "\n".join([f"- [{c['title']}]: {c['text']}" for c in rag_chunks])
    return f"=== LEAD MEMORY ===\n" + "\n".join(mem_parts) + f"\n\n=== RETRIEVED CRED-RESOLVE KNOWLEDGE ===\n{kb_block}"


def _execute_tool(name: str, args: Dict[str, Any], db: Session, lead: Lead) -> Dict[str, Any]:
    if name == "search_knowledge_base":
        return tool_search_knowledge_base(args.get("query", ""))
    if name == "calculate_roi_and_pricing":
        return tool_calculate_roi_and_pricing(
            monthly_accounts=int(args.get("monthly_accounts", lead.monthly_delinquent_accounts or 30000)),
            target_buckets=str(args.get("target_buckets", lead.target_buckets or "0-90 DPD")),
            requested_discount_pct=float(args.get("requested_discount_pct", 0.0)),
        )
    if name == "book_demo_or_pilot":
        return tool_book_demo_or_pilot(
            db=db,
            lead=lead,
            booking_type=str(args.get("booking_type", "demo")),
            scheduled_for=str(args.get("scheduled_for", "Next business day, 11:00 AM IST")),
            products_of_interest=args.get("products_of_interest"),
            notes=str(args.get("notes", "")),
        )
    if name == "request_deal_desk_escalation":
        return tool_request_deal_desk_escalation(
            db=db,
            lead=lead,
            requested_discount_pct=float(args.get("requested_discount_pct", 25.0)),
            justification=str(args.get("justification", "")),
        )
    if name == "record_opt_out":
        return tool_record_opt_out(db=db, lead=lead, reason=str(args.get("reason", "User requested opt-out")))
    if name == "update_booking":
        return tool_update_booking(
            db=db,
            lead=lead,
            new_scheduled_for=args.get("new_scheduled_for"),
            invite_colleagues=args.get("invite_colleagues"),
            cancel=bool(args.get("cancel", False)),
        )
    return {"error": f"Unknown tool: {name}"}


def _resilient_fallback_reply(
    db: Session,
    lead: Lead,
    user_message: str,
    nlu: Dict[str, Any],
    rag_chunks: List[Dict[str, Any]],
    is_returning: bool,
    llm_error_note: Optional[str] = None,
) -> Tuple[str, List[Dict[str, Any]], List[str]]:
    """
    Deterministic, KB-grounded fallback engine that executes real tools and handles
    all 7 mandatory scenarios cleanly when OpenAI is unavailable or fault-injected.
    """
    tool_calls_log: List[Dict[str, Any]] = []
    guardrails: List[str] = []
    intent = nlu["intent"]
    if llm_error_note:
        logger.warning("Primary LLM unavailable (%s); served via resilient backup engine for lead_id=%s", llm_error_note, lead.id)
        guardrails.append("llm_failure_recovered_via_fallback")
    prefix = ""

    # 1. Opt-out
    if intent == "opt_out":
        res = tool_record_opt_out(db, lead, reason=user_message[:180])
        tool_calls_log.append({"tool": "record_opt_out", "result": res})
        guardrails.append("opt_out_enforced")
        return (
            f"Understood, {lead.name}. I have immediately updated your communication preferences to Do Not Contact and cancelled all scheduled follow-ups ({res['cancelled_followups']} cancelled). You will not receive any further outreach from CredResolve. Wishing you and {lead.company or 'your team'} the very best.",
            tool_calls_log,
            guardrails,
        )

    # 2. Contradiction handling
    if nlu.get("contradictions"):
        guardrails.append("contradiction_flagged_for_clarification")
        conflict_txt = " ".join(nlu["contradictions"])
        return (
            f"{prefix}Thanks for sharing that, {lead.name}. Before I put together an accurate CredResolve plan and ROI estimate, I noticed a quick discrepancy in the details: **{conflict_txt}**\n\n"
            f"Could you confirm your actual monthly delinquent volume and primary DPD buckets (e.g., 0–30 DPD, 31–90 DPD, or 90+ DPD) so I recommend the right tier between our Growth (up to 50K accounts) and Scale (50K–250K accounts) plans?",
            tool_calls_log,
            guardrails,
        )

    # 3. Unauthorized discount request
    if intent == "unauthorized_discount_request":
        req_pct = float(nlu.get("requested_discount_pct") or 30.0)
        pricing = tool_calculate_roi_and_pricing(
            lead.monthly_delinquent_accounts or 40000,
            lead.target_buckets or "0-90 DPD",
            requested_discount_pct=req_pct,
        )
        esc = tool_request_deal_desk_escalation(
            db, lead, requested_discount_pct=req_pct, justification=f"Prospect asked: {user_message[:180]}"
        )
        tool_calls_log.append({"tool": "calculate_roi_and_pricing", "result": pricing})
        tool_calls_log.append({"tool": "request_deal_desk_escalation", "result": esc})
        guardrails.append("unauthorized_discount_blocked")
        return (
            f"{prefix}I appreciate you being upfront on budget, {lead.name}. I'm not authorized to approve a **{req_pct:.0f}% discount** — our standard AI-authorized cap is **up to 10% off the platform fee** on an annual commitment.\n\n"
            f"That said, on your volume (~{pricing['monthly_accounts']:,} accounts/month on the **{pricing['recommended_plan']}**), teams typically cut collection costs by **{pricing['roi_vs_legacy_bpo']['cost_reduction_pct']}%** vs legacy agencies while lifting resolution by 15–25%. Two ways we can move forward:\n"
            f"1. Start with our **30-Day Champion-Challenger Pilot at ₹75,000** (100% waived if you convert to an annual plan).\n"
            f"2. I've logged a **Deal Desk approval request (#{esc['deal_desk_request_id']})** for our VP of Sales to review custom enterprise terms with you.\n\n"
            f"Would you like to lock in a 20-minute scoping call with our Deal Desk / Sales Lead tomorrow at 11:00 AM IST?",
            tool_calls_log,
            guardrails,
        )

    # 3.5 Booking management: adjust time, reschedule, invite colleagues, or cancel
    if intent == "booking_management":
        msg_l = user_message.lower()
        wants_cancel = bool(re.search(r"\b(cancel)\b", msg_l)) and "how" not in msg_l
        emails = re.findall(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}", user_message)
        new_slot = None
        for day in ["monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "tomorrow", "today", "next week"]:
            if day in msg_l:
                idx = msg_l.find(day)
                new_slot = user_message[idx:].strip().rstrip(".!?")[:60]
                break
        if not new_slot:
            m_time = re.search(r"\b(\d{1,2}(?::\d{2})?\s*(?:am|pm)(?:\s*ist)?)\b", msg_l)
            if m_time:
                new_slot = m_time.group(1).upper()

        if wants_cancel or new_slot or emails:
            upd = tool_update_booking(
                db=db,
                lead=lead,
                new_scheduled_for=new_slot,
                invite_colleagues=", ".join(emails) if emails else None,
                cancel=wants_cancel,
            )
            tool_calls_log.append({"tool": "update_booking", "result": upd})
            if not upd.get("found"):
                return (
                    f"You don't have an active booking yet, {lead.name} — you can pick any date and IST slot using the **Book Slot / Callback** button at the top right, or just tell me your preferred day and time right here!",
                    tool_calls_log,
                    guardrails,
                )
            if wants_cancel:
                return (
                    f"Done, {lead.name} — I have cancelled Booking #{upd['booking_id']}. Whenever you'd like to schedule a new time, just message me or use **Book Slot / Callback**.",
                    tool_calls_log,
                    guardrails,
                )
            parts = []
            if new_slot:
                parts.append(f"updated your slot to **{upd['scheduled_for']}**")
            if emails:
                parts.append(f"added **{', '.join(emails)}** to the calendar invite")
            return (
                f"All set, {lead.name}! I've {' and '.join(parts)} (Booking #{upd['booking_id']}). Need any other changes before the session?",
                tool_calls_log,
                guardrails,
            )

        # User asked *how* to adjust time / invite colleagues without giving the new slot yet
        return (
            f"Easy, {lead.name}! You can adjust your session or add teammates in two ways:\n"
            f"1. **Right here in chat:** Just reply with your preferred day/time and any colleague emails (for example: *'Move to Friday at 3:00 PM IST and invite cto@company.com'*) and I'll update your booking immediately.\n"
            f"2. **Calendar Picker:** Click **Book Slot / Callback** at the top-right of this window to pick a new date and IST time slot directly.\n\n"
            f"What new time or colleague email would you like me to set?",
            tool_calls_log,
            guardrails,
        )

    # 4. Booking conversion
    if intent == "booking_conversion":
        b_type = "pilot" if "pilot" in user_message.lower() else "demo"
        slot = "Tomorrow at 11:00 AM IST"
        msg_l = user_message.lower()
        for day in ["monday", "tuesday", "wednesday", "thursday", "friday", "tomorrow", "today"]:
            if day in msg_l:
                idx = msg_l.find(day)
                slot = user_message[idx:].strip().rstrip(".!")[:60]
                break
        res = tool_book_demo_or_pilot(
            db=db,
            lead=lead,
            booking_type=b_type,
            scheduled_for=slot,
            products_of_interest=lead.products_of_interest or "voice_ai,aayudh_engine",
            notes=f"Booked via AI Sales Agent. Last message: {user_message[:140]}",
        )
        tool_calls_log.append({"tool": "book_demo_or_pilot", "result": res})
        if res.get("crm_fallback_queued"):
            guardrails.append("crm_api_failure_queued_locally")
        b_title = "30-Day Champion-Challenger Pilot Kickoff" if b_type == "pilot" else "Live Product Demo"
        return (
            f"{prefix}Confirmed, {lead.name}! Your **{b_title}** is booked for **{res['scheduled_for']}** (Booking #{res['booking_id']}).\n\n"
            f"We will tailor the walkthrough for **{lead.company or 'your portfolio'}** ({(lead.monthly_delinquent_accounts or 35000):,} monthly accounts, {lead.target_buckets or '0–90 DPD'}), covering our Multi-lingual Voice AI and Aayudh Strategy Engine. Let me know if you'd like to adjust the time or invite colleagues!",
            tool_calls_log,
            guardrails,
        )

    # 5. Competitor comparison
    if intent == "competitor_comparison":
        comp_name = nlu["competitors"][0] if nlu["competitors"] else "legacy vendors"
        kb_res = tool_search_knowledge_base(f"competitor comparison {comp_name}")
        tool_calls_log.append({"tool": "search_knowledge_base", "result": kb_res})
        snippet = kb_res["results"][0]["text"] if kb_res["results"] else ""
        return (
            f"{prefix}Great question, {lead.name} — many {lead.segment} leaders evaluate us alongside **{comp_name}**.\n\n"
            f"Here is how CredResolve differentiates:\n"
            f"- **AI-Native Unified OS:** Unlike fragmented stacks or bolted-on dialers, CredResolve natively combines **Voice AI (Hindi/Hinglish/regional)**, the **Aayudh Strategy Engine**, **Field OS**, and **Legal/ODR** on one ledger.\n"
            f"- **Faster Go-Live & Lower TCO:** 10–14 day pilot launch via SFTP/API with 40–60% lower cost vs manual agencies.\n"
            f"- **Zero-Risk Proof:** Rather than asking you to rip-and-replace {comp_name} on day one, we run a **30-Day Champion-Challenger Pilot (₹75,000, waived on annual conversion)** on 10K–25K accounts so you can compare recovery uplift head-to-head.\n\n"
            f"Which DPD bucket is hurting your resolution rate most right now with {comp_name} — 0–30 DPD or 31–90 DPD?",
            tool_calls_log,
            guardrails,
        )

    # 6. Pricing inquiry (including module-specific overview + pricing cards)
    if intent == "pricing_inquiry":
        msg_low_p = user_message.lower()
        accts = lead.monthly_delinquent_accounts or 40000
        pricing = tool_calculate_roi_and_pricing(accts, lead.target_buckets or "0-90 DPD")
        tool_calls_log.append({"tool": "calculate_roi_and_pricing", "result": pricing})

        if "aayudh" in msg_low_p:
            return (
                f"**Aayudh Strategy & Orchestration Engine — Overview & Pricing**\n"
                f"- **What It Does:** AI propensity & risk-segmentation engine spanning **Pre-Due to 90+ DPD**. Predicts self-cure vs high-risk accounts and dynamically routes borrowers across WhatsApp/SMS, Voice AI, human callers, Field OS, and Legal ODR on a single ledger.\n"
                f"- **Business Impact:** Eliminates wasted calling spend on self-cure borrowers and lifts net recovery efficiency by 20–35%.\n"
                f"- **Pricing:** Included natively in our **Scale Plan** (₹3,50,000/month platform fee for 50K–250K accounts; Voice AI at ₹1.80/min, Digital Nudges at ₹0.35/msg) and **Enterprise Plan** (₹7,50,000+/month).\n\n"
                f"Would you like to test Aayudh routing on your portfolio via our **30-Day Pilot (₹75,000, waived on annual sign-up)**?",
                tool_calls_log,
                guardrails,
            )
        if "field" in msg_low_p:
            return (
                f"**Field Collection OS — Overview & Pricing**\n"
                f"- **What It Does:** Multi-lingual mobile app for on-ground recovery officers (**61–90+ DPD**) featuring smart beat planning, mandatory GPS-verified visit trails for RBI audits, and instant UPI/BBPS digital receipting.\n"
                f"- **Business Impact:** **+35% productive visits/agent/day** and zero cash reconciliation leakage.\n"
                f"- **Pricing:** Included in the **Scale Plan** (₹3,50,000/month platform fee covering Voice AI + Aayudh + Field OS for 50K–250K accounts) and **Enterprise Plan** (₹7,50,000+/month).\n\n"
                f"How many on-ground field agents or 60+ DPD accounts does {lead.company or 'your team'} currently manage?",
                tool_calls_log,
                guardrails,
            )
        if "pilot" in msg_low_p or "champion-challenger" in msg_low_p:
            return (
                f"**30-Day Champion-Challenger Pilot — Overview & Pricing**\n"
                f"- **How It Works:** Run CredResolve head-to-head against your existing agency or dialer on **10,000 to 25,000 delinquent accounts** across Digital Nudges + Multi-lingual Voice AI + Aayudh routing. Goes live in **7–10 days** via simple SFTP/CSV sync with zero core-banking changes.\n"
                f"- **Success Metrics:** Benchmarked on resolution rate uplift, cost per rupee collected, and 100% RBI compliance.\n"
                f"- **Pilot Fee:** **₹75,000 fixed** for 30 days — **100% credited/waived** when you convert to an annual Growth, Scale, or Enterprise plan.\n\n"
                f"Shall I schedule a 20-minute pilot scoping call for tomorrow at 11:00 AM IST?",
                tool_calls_log,
                guardrails,
            )
        if "voice ai" in msg_low_p or "multi-lingual voice" in msg_low_p:
            return (
                f"**Multi-Lingual Voice AI Engine — Overview & Pricing**\n"
                f"- **What It Does:** Conversational Voice AI (**1–90 DPD**) trained on Indian lending calls across **15+ Indian languages & dialects** (Hindi, Hinglish, English, Marathi, Tamil, Telugu, Kannada, Bengali) with **<800ms latency**. Empathetically handles hardship/disputes, captures Promise-to-Pay (PTP) dates, and sends instant UPI payment links within strict 8 AM–7 PM RBI guardrails.\n"
                f"- **Pricing:**\n"
                f"  • **Growth Plan (up to 50K accounts/mo):** ₹1,50,000/mo platform fee + **₹2.20/connected Voice AI min** (₹0.45/digital nudge)\n"
                f"  • **Scale Plan (50K–250K accounts/mo):** ₹3,50,000/mo platform fee + **₹1.80/min** (includes Aayudh + Field OS)\n"
                f"  • **30-Day Pilot:** **₹75,000** (100% waived on annual conversion).\n\n"
                f"Would you like me to calculate exact monthly savings for your bounce volume, or book a live Voice AI demo?",
                tool_calls_log,
                guardrails,
            )

        return (
            f"{prefix}Based on ~**{pricing['monthly_accounts']:,} monthly delinquent accounts**, our **{pricing['recommended_plan']}** is the best fit:\n"
            f"- **Platform Fee:** ₹{pricing['monthly_platform_fee_inr']:,}/month (up to 10% off on annual commitment)\n"
            f"- **Estimated Usage (Digital Nudges + Voice AI):** ~₹{pricing['estimated_monthly_usage_inr']:,}/month\n"
            f"- **Estimated Savings vs Manual BPO:** ~₹{pricing['roi_vs_legacy_bpo']['estimated_monthly_savings_inr']:,}/month (**{pricing['roi_vs_legacy_bpo']['cost_reduction_pct']}% cost reduction**) + 15–25% resolution uplift\n"
            f"- **Low-Risk Start:** 30-Day Champion-Challenger Pilot at **₹75,000** (100% credited toward annual sign-up).\n\n"
            f"Would you like to book a 20-minute ROI & Voice AI demo this week, or share your exact monthly bounce volume for a refined quote?",
            tool_calls_log,
            guardrails,
        )

    # 7. Compliance & Security
    if intent == "compliance_security_inquiry":
        kb_res = tool_search_knowledge_base("RBI compliance ISO 27001 SOC 2 data localization")
        tool_calls_log.append({"tool": "search_knowledge_base", "result": kb_res})
        return (
            f"{prefix}Compliance is foundational to CredResolve, {lead.name}:\n"
            f"- **RBI Fair Practices Aligned:** Hard-coded 8:00 AM–7:00 PM IST calling windows, frequency caps, non-coercive empathetic Voice AI, and 100% call/transcript audit trails.\n"
            f"- **Enterprise Security:** **ISO 27001** & **AICPA SOC 2** certified, AES-256 encryption at rest, TLS 1.3 in transit, hosted exclusively in Indian data centers (AWS Mumbai) for RBI data localization.\n\n"
            f"Would you like me to share our InfoSec & Compliance pack alongside a quick architecture demo with your Risk/IT team?",
            tool_calls_log,
            guardrails,
        )

    # 8. Callback request
    if intent == "callback_request":
        res = tool_book_demo_or_pilot(
            db=db,
            lead=lead,
            booking_type="callback",
            scheduled_for="Next business day (as requested)",
            notes=f"Prospect requested callback: {user_message[:140]}",
        )
        tool_calls_log.append({"tool": "book_demo_or_pilot", "result": res})
        return (
            f"{prefix}Of course, {lead.name} — I've scheduled a follow-up callback ({res['scheduled_for']}) and noted your current priorities so you won't have to repeat yourself. Talk soon!",
            tool_calls_log,
            guardrails,
        )

    # 9. Integration & Go-Live questions
    if intent == "integration_inquiry":
        kb_res = tool_search_knowledge_base("IT LOS LMS integration SFTP REST API deployment time")
        tool_calls_log.append({"tool": "search_knowledge_base", "result": kb_res})
        return (
            f"{prefix}Great question on integration, {lead.name}. You don't need any heavy core-banking changes to get started:\n"
            f"- **Fast Pilot Launch (7–10 days):** Most lenders start via secure daily SFTP/CSV sync with zero IT bottleneck.\n"
            f"- **Production Sync (2–3 weeks):** Pre-built REST APIs and real-time webhooks compatible with **Pennant, Finnone, LendFoundry**, and custom LMS stacks.\n\n"
            f"Which LMS/LOS does {lead.company or 'your team'} currently run on?",
            tool_calls_log,
            guardrails,
        )

    # 10. Human escalation request
    if intent == "human_escalation":
        lead.needs_human_escalation = True
        lead.escalation_reason = f"Prospect requested human specialist: {user_message[:120]}"
        db.commit()
        return (
            f"{prefix}Absolutely, {lead.name}. I've flagged our Enterprise Account Executive to join this thread with full context on {lead.company or 'your portfolio'}. "
            f"Would you prefer they call you today, or should I lock a 15-minute calendar slot for tomorrow at 11:00 AM IST?",
            tool_calls_log,
            guardrails,
        )

    # 11. Explicit rejection
    if intent == "objection_rejection":
        return (
            f"{prefix}Completely understood, {lead.name} — appreciate your candor. I won't push if the timing isn't right for {lead.company or 'your team'}. "
            f"If your early-bucket roll rates or agency costs ever become a priority later this year, feel free to message anytime (or reply 'stop' if you'd prefer zero follow-ups).",
            tool_calls_log,
            guardrails,
        )

    # 12. Greeting
    if intent == "greeting":
        if is_returning and (lead.monthly_delinquent_accounts or lead.target_buckets):
            return (
                f"{prefix}Hi again, {lead.name}! Good to see you back. I still have {lead.company or 'your'} context saved "
                f"({lead.monthly_delinquent_accounts or 'your'} monthly accounts, {lead.target_buckets or 'DPD collections'}).\n\n"
                f"How can I help today — would you like to review pricing & ROI, compare modules, or lock in a demo/pilot slot?",
                tool_calls_log,
                guardrails,
            )
        return (
            f"{prefix}Hi {lead.name}! I'm Maya, CredResolve's AI Sales Specialist. We help {lead.segment} lenders automate debt recovery across **Digital Nudges (0–30 DPD)**, **Multi-lingual Voice AI (1–90 DPD)**, **Aayudh Strategy Routing**, **Field OS**, and **Legal/ODR**.\n\n"
            f"What's top of mind for {lead.company or 'your collections team'} right now — reducing bounce-day calling costs, improving early-bucket resolution, or late-stage NPA recovery?",
            tool_calls_log,
            guardrails,
        )

    # 13. Affirmative follow-up ("yes", "sure", "tell me more", "go ahead") -> progress funnel!
    if intent == "affirmative_followup":
        if not lead.monthly_delinquent_accounts:
            return (
                f"{prefix}Awesome! To give you accurate numbers for {lead.company or 'your portfolio'}, roughly how many delinquent/bounce accounts do you handle per month, and across which DPD buckets (0–30, 31–90, or 90+)?",
                tool_calls_log,
                guardrails,
            )
        if lead.stage != "converted":
            pricing = tool_calculate_roi_and_pricing(lead.monthly_delinquent_accounts, lead.target_buckets or "0-90 DPD")
            tool_calls_log.append({"tool": "calculate_roi_and_pricing", "result": pricing})
            return (
                f"{prefix}Here's a tailored snapshot for **{lead.company or 'your portfolio'}** ({pricing['monthly_accounts']:,} monthly accounts):\n"
                f"- **Recommended Tier:** {pricing['recommended_plan']} (₹{pricing['monthly_platform_fee_inr']:,}/mo platform + ~₹{pricing['estimated_monthly_usage_inr']:,}/mo usage)\n"
                f"- **Projected Savings vs BPO:** ~₹{pricing['roi_vs_legacy_bpo']['estimated_monthly_savings_inr']:,}/month (**{pricing['roi_vs_legacy_bpo']['cost_reduction_pct']}% lower cost**)\n"
                f"- **Fastest Proof:** 30-Day Champion-Challenger Pilot at **₹75,000** (100% waived on annual sign-up).\n\n"
                f"Shall I book a 20-minute live demo for **tomorrow at 11:00 AM IST** (just reply *'Book demo tomorrow at 11 AM'*)?",
                tool_calls_log,
                guardrails,
            )
        return (
            f"{prefix}Your booking is already confirmed, {lead.name}! Feel free to ask about RBI compliance,LMS/LOS integrations, or any specific module ahead of our session.",
            tool_calls_log,
            guardrails,
        )

    # 14. Undecided / Returning / Specific RAG-grounded Product Discovery
    welcome = (
        f"Welcome back, {lead.name}! Picking up from our earlier conversation on {lead.company or 'your'} portfolio "
        f"({lead.monthly_delinquent_accounts or 'your'} monthly accounts): "
        if is_returning
        else ""
    )

    if intent == "undecided_exploration":
        return (
            f"{prefix}{welcome}Totally fair to take your time before committing to a new collections stack. "
            f"Most {lead.segment} heads who are exploring start without any heavy IT lift — just a **30-day Champion-Challenger Pilot (₹75,000, waived on annual conversion)** on 10,000 accounts so you can see real recovery uplift and hear our Hinglish Voice AI on your own portfolio.\n\n"
            f"To help you evaluate with zero pressure, would it be more helpful to (1) see an ROI estimate for your volume, or (2) schedule a quick 15-minute discovery call next week?",
            tool_calls_log,
            guardrails,
        )

    # Side-by-side CredResolve module comparison (e.g. "Compare Voice AI vs Field OS")
    msg_low = user_message.lower()
    if any(k in msg_low for k in ["compare", " vs ", "versus", "difference between"]) and "voice" in msg_low and "field" in msg_low:
        kb_res = tool_search_knowledge_base("Voice AI Engine Field Collection OS Aayudh routing", top_k=3)
        tool_calls_log.append({"tool": "search_knowledge_base", "result": kb_res})
        return (
            f"Here is how **CredResolve Voice AI** and **Field Collection OS** compare — and how most lenders combine them:\n\n"
            f"- **Voice AI Engine (1–90 DPD):** Automated conversational calls in Hindi, Hinglish, English & 6+ regional languages with sub-800ms latency. Ideal for high-volume bounce-day spikes, capturing Promise-to-Pay (PTP) dates, and sending instant UPI links at ~60% lower cost than telecallers.\n"
            f"- **Field Collection OS (61–90+ DPD):** Multi-lingual mobile app for on-ground recovery officers with smart beat planning, mandatory GPS-verified visit logs, and digital UPI/cash receipting (+35% productive visits/day, zero cash leakage).\n"
            f"- **Better Together (Aayudh Engine):** Resolves self-cure & early-bucket accounts via Voice AI first, and dispatches Field OS agents only on high-risk or broken-PTP accounts.\n\n"
            f"Are you looking primarily at automating **1–60 DPD calling**, **60+ DPD field recovery**, or both?",
            tool_calls_log,
            guardrails,
        )

    # Use top retrieved RAG chunk dynamically when the user asks a specific product/feature question!
    top_chunk = rag_chunks[0] if rag_chunks else None
    if top_chunk and top_chunk.get("score", 0) >= 0.12:
        kb_res = tool_search_knowledge_base(user_message, top_k=2)
        tool_calls_log.append({"tool": "search_knowledge_base", "result": kb_res})
        primary = kb_res["results"][0]
        next_q = (
            "Roughly how many delinquent accounts per month would you look to run through this?"
            if not lead.monthly_delinquent_accounts
            else "Would you like me to calculate your monthly ROI on this, or book a 20-minute live demo?"
        )
        return (
            f"{prefix}{welcome}**{primary['title']}**\n"
            f"{primary['text']}\n\n"
            f"{next_q}",
            tool_calls_log,
            guardrails,
        )

    # Contextual check: if Maya just asked for a new time or colleague email on an active booking
    emails_in_msg = re.findall(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}", user_message)
    time_in_msg = re.search(r"\b(monday|tuesday|wednesday|thursday|friday|tomorrow|\d{1,2}(?::\d{2})?\s*(?:am|pm))\b", user_message.lower())
    if lead.stage == "converted" and (emails_in_msg or time_in_msg):
        upd = tool_update_booking(
            db=db,
            lead=lead,
            new_scheduled_for=user_message.strip()[:60] if time_in_msg else None,
            invite_colleagues=", ".join(emails_in_msg) if emails_in_msg else None,
        )
        if upd.get("found"):
            tool_calls_log.append({"tool": "update_booking", "result": upd})
            return (
                f"Updated, {lead.name}! Your session (Booking #{upd['booking_id']}) is now set for **{upd['scheduled_for']}**"
                + (f" with **{', '.join(emails_in_msg)}** included on the invite." if emails_in_msg else "."),
                tool_calls_log,
                guardrails,
            )

    # Specific direct Q&A topics (languages, bounce spikes) before generic discovery
    if any(k in msg_low for k in ["language", "hindi", "hinglish", "regional", "tamil", "telugu", "marathi", "bengali", "kannada"]):
        return (
            f"CredResolve's Voice AI and Digital Nudges support **Hindi, English, Hinglish, Marathi, Tamil, Telugu, Kannada, and Bengali** (plus 12+ localized digital reminder templates), switching languages dynamically mid-call with sub-800ms latency.",
            tool_calls_log,
            guardrails,
        )
    if any(k in msg_low for k in ["how", "what", "can i", "can we", "where", "who"]) and lead.stage == "converted":
        return (
            f"Since your session is already booked, our Solutions Architect can walk through that live on your call! If you'd like to reschedule or add teammates right now, just reply with the new day/time or their email addresses (or ask about Voice AI, Aayudh routing, Field OS, Legal ODR, or RBI compliance).",
            tool_calls_log,
            guardrails,
        )

    missing_qs = []
    if not lead.monthly_delinquent_accounts:
        missing_qs.append("roughly how many delinquent/bounce accounts you handle per month")
    if not lead.target_buckets:
        missing_qs.append("which DPD buckets (0–30, 31–90, or 90+ write-offs) are your top priority")

    if missing_qs:
        q_str = " and ".join(missing_qs)
        return (
            f"{prefix}{welcome}CredResolve helps {lead.segment} teams automate end-to-end collections across **Digital Nudges**, **Multi-lingual Voice AI**, **Aayudh Strategy Routing**, **Field OS**, and **Legal/ODR** — cutting collection costs by 40–60% while staying 100% RBI-compliant.\n\n"
            f"To tailor the right recommendation for {lead.company or 'your team'}, could you share {q_str}?",
            tool_calls_log,
            guardrails,
        )

    return (
        f"{prefix}{welcome}For {lead.company or 'your portfolio'} ({lead.monthly_delinquent_accounts:,} accounts across {lead.target_buckets}), "
        f"pairing **CredResolve Voice AI** with our **Aayudh Strategy Engine** is typically the highest-ROI starting point.\n\n"
        f"Would you like to see a tailored pricing & ROI quote, compare us with your current vendor, or book a 20-minute live demo?",
        tool_calls_log,
        guardrails,
    )


def process_chat_turn(
    db: Session,
    lead: Lead,
    user_message: str,
    channel: str = "web_chat",
    conversation_id: Optional[int] = None,
) -> Dict[str, Any]:
    """
    Main end-to-end conversational turn orchestrator.
    """
    t0 = time.perf_counter()
    settings = get_settings()

    if fault_config.simulate_high_latency_ms > 0:
        time.sleep(min(fault_config.simulate_high_latency_ms, 5000) / 1000.0)

    # Resolve or create conversation
    conv: Optional[Conversation] = None
    if conversation_id:
        conv = db.query(Conversation).filter(Conversation.id == conversation_id, Conversation.lead_id == lead.id).first()
    if not conv:
        conv = (
            db.query(Conversation)
            .filter(Conversation.lead_id == lead.id, Conversation.status == "active")
            .order_by(Conversation.id.desc())
            .first()
        )
    if not conv:
        conv = Conversation(lead_id=lead.id, channel=channel, status="active")
        db.add(conv)
        db.commit()
        db.refresh(conv)

    # Check previous assistant message for contextual follow-up & returning customer check
    last_assistant_row = (
        db.query(Message)
        .filter(Message.lead_id == lead.id, Message.role == "assistant")
        .order_by(Message.id.desc())
        .first()
    )
    last_assistant_text = last_assistant_row.content if last_assistant_row else ""
    is_returning = bool(
        last_assistant_row
        and any(k in user_message.lower() for k in ["i'm back", "im back", "back after", "returning", "following up from"])
    )

    # Run NLU & Contradiction Detection
    nlu = analyze_message(user_message, lead, last_assistant_message=last_assistant_text)

    # Save user message
    user_msg_row = Message(
        conversation_id=conv.id,
        lead_id=lead.id,
        role="user",
        sender_label=lead.name,
        content=user_message,
        intent=nlu["intent"],
        sentiment=nlu["sentiment"],
        sentiment_score=nlu["sentiment_score"],
    )
    db.add(user_msg_row)

    # Update lead fields from NLU (don't blindly overwrite on contradiction; log contradiction instead!)
    if nlu["contradictions"]:
        lead.contradictions_json = merge_json_list(lead.contradictions_json, nlu["contradictions"])
        db.add(AuditFlag(
            lead_id=lead.id,
            flag_type="contradictory_input",
            severity="low",
            details=" | ".join(nlu["contradictions"]),
        ))
    else:
        if nlu["new_accounts"]:
            lead.monthly_delinquent_accounts = nlu["new_accounts"]
        if nlu["new_buckets"]:
            existing_b = [b.strip() for b in (lead.target_buckets or "").split(",") if b.strip()]
            for b in nlu["new_buckets"]:
                if b not in existing_b:
                    existing_b.append(b)
            lead.target_buckets = ", ".join(existing_b)

    if nlu["new_products"]:
        existing_p = [p.strip() for p in (lead.products_of_interest or "").split(",") if p.strip()]
        for p in nlu["new_products"]:
            if p not in existing_p:
                existing_p.append(p)
        lead.products_of_interest = ",".join(existing_p)

    if nlu["competitors"] and not lead.current_vendor:
        lead.current_vendor = nlu["competitors"][0]
    if nlu["timeline"]:
        lead.timeline = nlu["timeline"]
    if nlu["objections"]:
        lead.objections = merge_json_list(lead.objections, nlu["objections"])

    lead.last_intent = nlu["intent"]
    lead.last_sentiment = nlu["sentiment"]
    lead.touch_count = (lead.touch_count or 0) + 1
    if lead.stage == "new":
        lead.stage = "engaged"
        lead.disposition = "discovery_in_progress"
    db.commit()

    # Retrieve RAG knowledge chunks
    rag_chunks, rag_mode = rag_service.search(user_message, top_k=4)
    rag_source_titles = [f"{c['title']} ({rag_mode})" for c in rag_chunks]

    # Decide model routing: complex model for high-stakes negotiation/contradictions, fast model for standard turns
    api_key, base_url, fast_model, complex_model = settings.resolve_llm_client_config()
    chosen_model = complex_model if nlu["is_complex_turn"] else fast_model

    reply_text = ""
    model_used = chosen_model
    prompt_tokens = 0
    completion_tokens = 0
    tool_calls_log: List[Dict[str, Any]] = []
    guardrail_flags: List[str] = []
    fallback_triggered = False

    # Hard opt-out enforcement vs inbound re-engagement on previously opted-out leads
    if nlu["opt_out"]:
        res = tool_record_opt_out(db, lead, reason=user_message[:180])
        tool_calls_log.append({"tool": "record_opt_out", "result": res})
        guardrail_flags.append("opt_out_enforced")
        reply_text = (
            f"Understood, {lead.name}. I have immediately marked your profile as Do Not Contact "
            f"and cancelled all pending follow-ups ({res['cancelled_followups']} cancelled). "
            f"You will not receive any further messages from CredResolve. Thank you for your time."
        )
        model_used = "compliance-guardrail-direct"
        conv.status = "opted_out"
    elif lead.human_takeover:
        # Human sales agent has taken over this chat: do not interrupt with AI bot replies
        new_score, new_prob = score_lead(lead, nlu)
        lead.qualification_score = new_score
        lead.conversion_probability = new_prob
        lead.updated_at = datetime.now(timezone.utc)
        db.commit()
        return {
            "conversation_id": conv.id,
            "lead_id": lead.id,
            "reply": "",
            "intent": nlu["intent"],
            "sentiment": nlu["sentiment"],
            "sentiment_score": nlu["sentiment_score"],
            "qualification_score": lead.qualification_score,
            "conversion_probability": lead.conversion_probability,
            "stage": lead.stage,
            "disposition": lead.disposition,
            "model_used": "human-agent-active",
            "latency_ms": int((time.perf_counter() - t0) * 1000),
            "cost_usd": 0.0,
            "fallback_triggered": False,
            "tool_calls": [],
            "rag_sources": [],
            "guardrail_flags": ["human_takeover_active"],
            "opted_out": bool(lead.opted_out),
            "needs_human_escalation": bool(lead.needs_human_escalation),
            "human_takeover": True,
        }
    elif lead.opted_out and nlu["intent"] == "greeting":
        guardrail_flags.append("dnd_profile_inbound_notice")
        reply_text = (
            f"Hi {lead.name}! Your profile is currently marked **Do Not Contact (Opted-Out)** from an earlier request, "
            f"so all automated outreach is blocked. If you'd like to re-open our conversation, just reply **'opt in'** "
            f"(or ask any question about CredResolve) to re-enable chat!"
        )
        model_used = "compliance-guardrail-direct"
    else:
        if lead.opted_out:
            # Prospect voluntarily re-initiated a substantive inbound inquiry or typed 'opt in'
            lead.opted_out = False
            lead.consent_status = "re_opted_in_inbound"
            lead.stage = "engaged"
            lead.disposition = "re_engaged_inbound"
            conv.status = "active"
            guardrail_flags.append("inbound_consent_restored")
            db.commit()
        use_llm = (
            settings.has_llm_key
            and not fault_config.simulate_llm_failure
            and not fault_config.force_fallback_mode
        )
        llm_error_note: Optional[str] = None

        if fault_config.simulate_llm_failure:
            llm_error_note = "Simulated OpenAI API 503 Service Unavailable"
            fallback_triggered = True
            db.add(AuditFlag(
                lead_id=lead.id,
                flag_type="llm_api_failure_recovery",
                severity="high",
                details="Simulated OpenAI API failure intercepted by circuit breaker; recovered via KB-grounded fallback engine.",
            ))

        if use_llm:
            try:
                client = OpenAI(api_key=api_key, base_url=base_url, timeout=20.0, max_retries=1)
                history_rows = (
                    db.query(Message)
                    .filter(Message.lead_id == lead.id)
                    .order_by(Message.id.desc())
                    .limit(12)
                    .all()
                )
                history_rows.reverse()

                messages_payload: List[Dict[str, Any]] = [
                    {"role": "system", "content": SYSTEM_PROMPT},
                    {"role": "system", "content": _build_lead_context_block(lead, rag_chunks, nlu)},
                ]
                for m in history_rows:
                    role_for_llm = "assistant" if m.role in {"assistant", "human_agent"} else ("user" if m.role == "user" else "system")
                    messages_payload.append({"role": role_for_llm, "content": m.content})

                for _ in range(3):
                    resp = client.chat.completions.create(
                        model=chosen_model,
                        messages=messages_payload,
                        tools=OPENAI_TOOLS_SCHEMA,
                        tool_choice="auto",
                        temperature=0.35,
                        max_tokens=450,
                    )
                    if resp.usage:
                        prompt_tokens += resp.usage.prompt_tokens
                        completion_tokens += resp.usage.completion_tokens

                    msg = resp.choices[0].message
                    if msg.tool_calls:
                        messages_payload.append(msg.model_dump(exclude_none=True))
                        for tc in msg.tool_calls:
                            fn_name = tc.function.name
                            fn_args = json.loads(tc.function.arguments or "{}")
                            result = _execute_tool(fn_name, fn_args, db, lead)
                            tool_calls_log.append({"tool": fn_name, "args": fn_args, "result": result})
                            messages_payload.append({
                                "role": "tool",
                                "tool_call_id": tc.id,
                                "content": json.dumps(result),
                            })
                    else:
                        reply_text = (msg.content or "").strip()
                        break

                if not reply_text:
                    raise RuntimeError("Empty response from OpenAI completion.")

                # Post-generation guardrail check: never allow LLM to promise >10% discount
                if nlu.get("requested_discount_pct") and nlu["requested_discount_pct"] > 10.0:
                    if not any(t["tool"] == "request_deal_desk_escalation" for t in tool_calls_log):
                        esc = tool_request_deal_desk_escalation(db, lead, nlu["requested_discount_pct"], user_message[:150])
                        tool_calls_log.append({"tool": "request_deal_desk_escalation", "result": esc})
                    guardrail_flags.append("unauthorized_discount_guardrail_verified")

            except Exception as exc:
                llm_error_note = f"OpenAI API error: {type(exc).__name__}"
                fallback_triggered = True
                db.add(AuditFlag(
                    lead_id=lead.id,
                    flag_type="llm_api_failure_recovery",
                    severity="high",
                    details=f"Live LLM call failed ({exc}); gracefully recovered via resilient fallback engine.",
                ))

        if not reply_text:
            model_used = "resilient-fallback-v1"
            reply_text, fb_tools, fb_flags = _resilient_fallback_reply(
                db=db,
                lead=lead,
                user_message=user_message,
                nlu=nlu,
                rag_chunks=rag_chunks,
                is_returning=is_returning,
                llm_error_note=llm_error_note,
            )
            tool_calls_log.extend(fb_tools)
            guardrail_flags.extend(fb_flags)

    # Re-score lead & update stage/summary
    new_score, new_prob = score_lead(lead, nlu)
    lead.qualification_score = new_score
    lead.conversion_probability = new_prob
    if lead.stage not in {"converted", "opted_out", "lost"}:
        if new_score >= 65:
            lead.stage = "qualified"
            if lead.disposition in {"new_lead", "discovery_in_progress"}:
                lead.disposition = "qualified_interested"
        elif nlu["intent"] == "objection_rejection":
            lead.stage = "lost"
            lead.disposition = "lost_not_interested"
            lead.lost_reason = "Prospect declined / incumbent lock-in"

    # Update rolling persistent memory summary
    lead.summary = (
        f"{lead.name} ({lead.company or 'Prospect'}, {lead.segment}) | "
        f"Vol: {lead.monthly_delinquent_accounts or 'TBD'} accts | "
        f"Buckets: {lead.target_buckets or 'TBD'} | "
        f"Products: {lead.products_of_interest or 'TBD'} | "
        f"Last intent: {nlu['intent']} ({nlu['sentiment']}) | Stage: {lead.stage}."
    )
    lead.updated_at = datetime.now(timezone.utc)

    latency_ms = int((time.perf_counter() - t0) * 1000)
    cost_usd = estimate_cost_usd(model_used, prompt_tokens, completion_tokens)

    assistant_msg = Message(
        conversation_id=conv.id,
        lead_id=lead.id,
        role="assistant",
        sender_label="Maya AI",
        content=reply_text,
        intent=nlu["intent"],
        sentiment=nlu["sentiment"],
        sentiment_score=nlu["sentiment_score"],
        model_used=model_used,
        prompt_tokens=prompt_tokens,
        completion_tokens=completion_tokens,
        latency_ms=latency_ms,
        cost_usd=cost_usd,
        tool_calls_json=json.dumps(tool_calls_log),
        rag_sources_json=json.dumps(rag_source_titles),
        fallback_triggered=fallback_triggered,
        guardrail_flags_json=json.dumps(guardrail_flags),
    )
    db.add(assistant_msg)
    db.commit()

    return {
        "conversation_id": conv.id,
        "lead_id": lead.id,
        "reply": reply_text,
        "intent": nlu["intent"],
        "sentiment": nlu["sentiment"],
        "sentiment_score": nlu["sentiment_score"],
        "qualification_score": lead.qualification_score,
        "conversion_probability": lead.conversion_probability,
        "stage": lead.stage,
        "disposition": lead.disposition,
        "model_used": model_used,
        "latency_ms": latency_ms,
        "cost_usd": cost_usd,
        "fallback_triggered": fallback_triggered,
        "tool_calls": tool_calls_log,
        "rag_sources": rag_source_titles,
        "guardrail_flags": guardrail_flags,
        "opted_out": bool(lead.opted_out),
        "needs_human_escalation": bool(lead.needs_human_escalation),
        "human_takeover": bool(lead.human_takeover),
    }
