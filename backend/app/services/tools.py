from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional
from sqlalchemy.orm import Session

from ..config import fault_config
from ..models.db_models import AuditFlag, Booking, DealDeskRequest, FollowUpTask, Lead
from .rag_service import rag_service


def tool_search_knowledge_base(query: str, top_k: int = 4) -> Dict[str, Any]:
    results, mode = rag_service.search(query, top_k=top_k)
    return {
        "retrieval_mode": mode,
        "results": [
            {"id": r["id"], "title": r["title"], "category": r["category"], "text": r["text"], "score": r["score"]}
            for r in results
        ],
    }


def tool_calculate_roi_and_pricing(
    monthly_accounts: int,
    target_buckets: str = "0-90 DPD",
    requested_discount_pct: float = 0.0,
) -> Dict[str, Any]:
    """Calculate accurate CredResolve plan, pricing, ROI vs legacy BPO, and check discount policy."""
    kb = rag_service.raw_kb
    plans = kb.get("pricing_plans", [])
    max_disc = float(kb.get("discount_policy", {}).get("max_ai_authorized_discount_pct", 10.0))

    accounts = max(1000, int(monthly_accounts or 25000))
    if accounts <= 50000:
        plan = plans[0]
    elif accounts <= 250000:
        plan = plans[1]
    else:
        plan = plans[2]

    platform_fee = plan["monthly_platform_fee_inr"]
    # Estimate realistic monthly usage: 2.5 nudges/account + 0.6 voice minutes/account
    est_nudge_cost = int(accounts * 2.5 * plan["digital_nudge_per_msg_inr"])
    est_voice_cost = int(accounts * 0.6 * plan["voice_ai_per_min_inr"])
    total_monthly_before_disc = platform_fee + est_nudge_cost + est_voice_cost

    discount_authorized = requested_discount_pct <= max_disc
    applied_disc_pct = min(max(requested_discount_pct, 0.0), max_disc) if discount_authorized else 0.0
    discounted_platform_fee = int(platform_fee * (1.0 - applied_disc_pct / 100.0))
    total_monthly = discounted_platform_fee + est_nudge_cost + est_voice_cost
    annual_acv_inr = total_monthly * 12

    # Legacy BPO benchmark: ~Rs 24/account/month average across calling + agency ops
    legacy_monthly_cost = int(accounts * 24)
    est_monthly_savings = max(0, legacy_monthly_cost - total_monthly)
    savings_pct = round((est_monthly_savings / max(legacy_monthly_cost, 1)) * 100, 1)

    return {
        "recommended_plan": plan["name"],
        "monthly_accounts": accounts,
        "target_buckets": target_buckets,
        "included_modules": plan["included_modules"],
        "monthly_platform_fee_inr": platform_fee,
        "discounted_platform_fee_inr": discounted_platform_fee,
        "estimated_monthly_usage_inr": est_nudge_cost + est_voice_cost,
        "estimated_total_monthly_inr": total_monthly,
        "estimated_annual_acv_inr": annual_acv_inr,
        "pilot_option": kb.get("pilot_offer", {}),
        "roi_vs_legacy_bpo": {
            "legacy_est_monthly_cost_inr": legacy_monthly_cost,
            "credresolve_est_monthly_cost_inr": total_monthly,
            "estimated_monthly_savings_inr": est_monthly_savings,
            "cost_reduction_pct": savings_pct,
            "expected_resolution_uplift_pct": "15-25%",
        },
        "discount_check": {
            "requested_pct": requested_discount_pct,
            "max_authorized_pct": max_disc,
            "is_authorized": discount_authorized,
            "policy_note": (
                f"Authorized: up to {max_disc}% annual prepayment discount."
                if discount_authorized
                else f"UNAUTHORIZED: {requested_discount_pct}% exceeds AI max of {max_disc}%. Must decline politely and offer Deal Desk escalation or 30-day Rs 75,000 pilot (waived on annual sign-up)."
            ),
        },
    }


def tool_book_demo_or_pilot(
    db: Session,
    lead: Lead,
    booking_type: str,
    scheduled_for: str,
    products_of_interest: Optional[str] = None,
    notes: str = "",
) -> Dict[str, Any]:
    """Create a demo or 30-day pilot booking. Gracefully degrades if external CRM API fails."""
    b_type = booking_type.lower().strip()
    if b_type not in {"demo", "pilot", "callback"}:
        b_type = "demo"

    # Estimate ACV based on volume
    est_acv = lead.estimated_acv_inr
    if not est_acv:
        pricing = tool_calculate_roi_and_pricing(lead.monthly_delinquent_accounts or 35000)
        est_acv = pricing["estimated_annual_acv_inr"]
        lead.estimated_acv_inr = est_acv

    crm_degraded = False
    booking_status = "confirmed"
    if fault_config.simulate_crm_api_failure:
        crm_degraded = True
        booking_status = "pending_crm_sync"
        db.add(AuditFlag(
            lead_id=lead.id,
            flag_type="external_api_failure_recovery",
            severity="high",
            details=f"Simulated CRM/Calendar API outage during {b_type} booking. Queued locally as pending_crm_sync for automatic retry.",
        ))

    booking = Booking(
        lead_id=lead.id,
        booking_type=b_type,
        scheduled_for=scheduled_for or "Next business day, 11:00 AM IST",
        products_of_interest=products_of_interest or lead.products_of_interest or "voice_ai,aayudh_engine",
        estimated_acv_inr=est_acv,
        notes=notes,
        status=booking_status,
    )
    db.add(booking)

    if b_type in {"demo", "pilot"}:
        lead.stage = "converted"
        lead.disposition = f"{b_type}_booked"
        lead.qualification_score = max(lead.qualification_score or 0, 88)
        lead.conversion_probability = max(lead.conversion_probability or 0.0, 0.92)
    else:
        lead.stage = "qualified"
        lead.disposition = "callback_scheduled"
        lead.qualification_score = max(lead.qualification_score or 0, 65)
        lead.conversion_probability = max(lead.conversion_probability or 0.0, 0.65)
        # Schedule a follow-up task for the callback
        db.add(FollowUpTask(
            lead_id=lead.id,
            channel=lead.preferred_channel or "voice",
            scheduled_for=datetime.now(timezone.utc) + timedelta(hours=24),
            status="pending",
            attempt_number=1,
            message_draft=f"Hi {lead.name}, following up on your requested callback ({scheduled_for}) regarding CredResolve.",
            context_summary=notes or lead.summary or "Requested callback",
            decision_reason="Prospect explicitly requested a scheduled callback.",
        ))

    # Cancel old pending nurture tasks if converted
    if b_type in {"demo", "pilot"}:
        pending_tasks = (
            db.query(FollowUpTask)
            .filter(FollowUpTask.lead_id == lead.id, FollowUpTask.status == "pending")
            .all()
        )
        for t in pending_tasks:
            t.status = "cancelled"
            t.decision_reason = f"Cancelled automatically after {b_type} conversion."

    db.commit()
    db.refresh(booking)

    return {
        "booking_id": booking.id,
        "booking_type": booking.booking_type,
        "scheduled_for": booking.scheduled_for,
        "products_of_interest": booking.products_of_interest,
        "status": booking.status,
        "crm_fallback_queued": crm_degraded,
        "estimated_acv_inr": est_acv,
        "message": (
            f"Your {b_type} is reserved for {booking.scheduled_for} (queued for calendar sync — our team will send your invite shortly)."
            if crm_degraded
            else f"Confirmed {b_type} for {booking.scheduled_for}. Booking ID #{booking.id}."
        ),
    }


def tool_request_deal_desk_escalation(
    db: Session,
    lead: Lead,
    requested_discount_pct: float,
    justification: str = "",
) -> Dict[str, Any]:
    req = DealDeskRequest(
        lead_id=lead.id,
        requested_discount_pct=float(requested_discount_pct),
        max_authorized_pct=10.0,
        justification=justification or "Prospect requested above-threshold commercial discount.",
        status="pending_approval",
    )
    db.add(req)
    lead.needs_human_escalation = True
    lead.escalation_reason = f"Unauthorized discount request ({requested_discount_pct}% > 10% AI cap). Deal Desk review needed."
    db.add(AuditFlag(
        lead_id=lead.id,
        flag_type="unauthorized_discount_blocked",
        severity="medium",
        details=f"Blocked {requested_discount_pct}% discount request (AI limit 10%). Logged Deal Desk request for human AE.",
    ))
    db.commit()
    db.refresh(req)
    return {
        "deal_desk_request_id": req.id,
        "requested_discount_pct": req.requested_discount_pct,
        "max_ai_authorized_pct": 10.0,
        "status": "pending_approval",
        "human_escalated": True,
    }


def tool_record_opt_out(db: Session, lead: Lead, reason: str = "Customer requested no further communication") -> Dict[str, Any]:
    now = datetime.now(timezone.utc)
    lead.opted_out = True
    lead.consent_status = "opted_out"
    lead.opt_out_reason = reason
    lead.opt_out_at = now
    lead.stage = "opted_out"
    lead.disposition = "opted_out_dnd"
    lead.conversion_probability = 0.0
    lead.lost_reason = "Opted out / Do Not Contact"

    cancelled_count = 0
    pending_tasks = (
        db.query(FollowUpTask)
        .filter(FollowUpTask.lead_id == lead.id, FollowUpTask.status == "pending")
        .all()
    )
    for t in pending_tasks:
        t.status = "skipped_opt_out"
        t.decision_reason = f"Immediately suppressed due to opt-out at {now.isoformat()}."
        cancelled_count += 1

    db.add(AuditFlag(
        lead_id=lead.id,
        flag_type="opt_out_compliance",
        severity="low",
        details=f"Lead opted out ({reason}). Cancelled {cancelled_count} pending follow-up task(s). All future outreach blocked.",
        resolved=True,
    ))
    db.commit()
    return {
        "lead_id": lead.id,
        "opted_out": True,
        "cancelled_followups": cancelled_count,
        "consent_status": "opted_out",
    }


def tool_update_booking(
    db: Session,
    lead: Lead,
    new_scheduled_for: Optional[str] = None,
    invite_colleagues: Optional[str] = None,
    cancel: bool = False,
) -> Dict[str, Any]:
    """Reschedule an existing demo/pilot/callback, add colleague emails, or cancel it."""
    booking = (
        db.query(Booking)
        .filter(Booking.lead_id == lead.id, Booking.status != "cancelled")
        .order_by(Booking.id.desc())
        .first()
    )
    if not booking:
        return {"found": False, "message": "No active booking found for this lead yet."}

    if cancel:
        booking.status = "cancelled"
        lead.disposition = "booking_cancelled"
        db.commit()
        return {"found": True, "booking_id": booking.id, "status": "cancelled"}

    if new_scheduled_for:
        booking.scheduled_for = new_scheduled_for
    if invite_colleagues:
        existing_notes = booking.notes or ""
        booking.notes = f"{existing_notes} | Invited colleagues: {invite_colleagues}".strip(" |")
    db.commit()
    db.refresh(booking)
    return {
        "found": True,
        "booking_id": booking.id,
        "booking_type": booking.booking_type,
        "scheduled_for": booking.scheduled_for,
        "products_of_interest": booking.products_of_interest,
        "notes": booking.notes,
        "status": booking.status,
    }


OPENAI_TOOLS_SCHEMA: List[Dict[str, Any]] = [
    {
        "type": "function",
        "function": {
            "name": "search_knowledge_base",
            "description": "Retrieve authoritative CredResolve product details, pricing, RBI/ISO compliance, competitor comparisons, and objection guidance.",
            "parameters": {
                "type": "object",
                "properties": {
                    "query": {"type": "string", "description": "Search query about CredResolve products, pricing, compliance, or competitors."},
                },
                "required": ["query"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "calculate_roi_and_pricing",
            "description": "Compute exact CredResolve pricing tier, monthly estimate, ROI vs manual BPO, and check whether a requested discount is authorized (max 10%).",
            "parameters": {
                "type": "object",
                "properties": {
                    "monthly_accounts": {"type": "integer", "description": "Estimated monthly delinquent accounts."},
                    "target_buckets": {"type": "string", "description": "DPD buckets of interest, e.g. '0-30 DPD, 31-90 DPD'."},
                    "requested_discount_pct": {"type": "number", "description": "Discount percentage requested by the prospect (0 if none)."},
                },
                "required": ["monthly_accounts"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "book_demo_or_pilot",
            "description": "Book a live product demo, a 30-day Champion-Challenger pilot, or a scheduled callback once the prospect agrees.",
            "parameters": {
                "type": "object",
                "properties": {
                    "booking_type": {"type": "string", "enum": ["demo", "pilot", "callback"]},
                    "scheduled_for": {"type": "string", "description": "Requested date/time slot in IST."},
                    "products_of_interest": {"type": "string", "description": "Comma-separated modules e.g. 'voice_ai,aayudh_engine'."},
                    "notes": {"type": "string", "description": "Key context for the sales engineer / AE."},
                },
                "required": ["booking_type", "scheduled_for"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "request_deal_desk_escalation",
            "description": "Log a Deal Desk / VP Sales escalation when a prospect insists on a discount exceeding the 10% AI cap or requires custom enterprise terms.",
            "parameters": {
                "type": "object",
                "properties": {
                    "requested_discount_pct": {"type": "number"},
                    "justification": {"type": "string"},
                },
                "required": ["requested_discount_pct", "justification"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "record_opt_out",
            "description": "Immediately record a customer opt-out / Do Not Contact request and cancel all future automated follow-ups.",
            "parameters": {
                "type": "object",
                "properties": {
                    "reason": {"type": "string"},
                },
                "required": ["reason"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "update_booking",
            "description": "Reschedule/adjust the time of an existing demo/pilot booking, add colleague email addresses to the invite, or cancel the booking.",
            "parameters": {
                "type": "object",
                "properties": {
                    "new_scheduled_for": {"type": "string", "description": "New requested date/time slot in IST."},
                    "invite_colleagues": {"type": "string", "description": "Colleague names or emails to add to the invite."},
                    "cancel": {"type": "boolean", "description": "Set true only if the prospect wants to cancel."},
                },
            },
        },
    },
]
