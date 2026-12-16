from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List
from sqlalchemy.orm import Session

from ..models.db_models import FollowUpTask, Lead

MAX_FOLLOWUP_ATTEMPTS = 3


def _choose_channel(lead: Lead) -> str:
    if lead.needs_human_escalation:
        return "human_ae"
    pref = (lead.preferred_channel or "").lower()
    if pref in {"whatsapp", "email", "voice"}:
        return pref
    seg = (lead.segment or "").upper()
    if seg in {"BANK", "ARC"}:
        return "email"
    return "whatsapp"


def _build_followup_message(lead: Lead, attempt: int, channel: str) -> str:
    company = lead.company or "your team"
    buckets = lead.target_buckets or "0-90 DPD"
    if channel == "human_ae":
        return (
            f"[AE HANDOFF] Lead {lead.name} ({company}, {lead.segment}) requires human intervention. "
            f"Reason: {lead.escalation_reason or 'High-value enterprise negotiation'}. "
            f"Context: {lead.summary or 'See conversation history'}."
        )
    if lead.last_intent == "competitor_comparison":
        return (
            f"Hi {lead.name}, following up on our discussion comparing CredResolve with {lead.current_vendor or 'your current setup'} "
            f"for {company}'s {buckets} portfolio. Happy to share a 1-page Champion-Challenger Pilot blueprint "
            f"(30 days, Rs 75K waived on annual sign-up) so you can benchmark real recovery uplift risk-free. Shall I send it over?"
        )
    if lead.last_intent == "undecided_exploration":
        return (
            f"Hi {lead.name}, no rush at all on {company}'s collections roadmap. "
            f"Whenever you have 2 minutes, I can share a live Hindi/Hinglish Voice AI call sample + a quick ROI model "
            f"for your {buckets} accounts. Would WhatsApp or email work better?"
        )
    if attempt == 1:
        return (
            f"Hi {lead.name}, picking up from our CredResolve chat regarding {company}'s {buckets} collections. "
            f"We can launch a low-lift 30-day pilot in under 10 days via simple SFTP sync. Would a 15-min demo this week help?"
        )
    return (
        f"Hi {lead.name}, checking in one last time on {company}'s collections automation plans. "
        f"If now isn't the right quarter, just let me know and I'll pause outreach—or reply if you'd like to revisit our ROI estimate."
    )


def run_autonomous_followup_cycle(db: Session, execute_immediately: bool = False) -> Dict[str, Any]:
    """
    Autonomously evaluates all leads to decide:
    - Which leads need follow-up
    - When to reach out & on which channel
    - What context to carry forward
    - When to stop pursuing
    - When to escalate to a human AE
    Strictly enforces consent & opt-out rules.
    """
    now = datetime.now(timezone.utc)
    leads = db.query(Lead).all()

    scheduled_count = 0
    sent_count = 0
    skipped_opt_out_count = 0
    escalated_count = 0
    created_or_updated: List[Dict[str, Any]] = []

    for lead in leads:
        # 1. Strict Opt-Out Enforcement
        if lead.opted_out or lead.consent_status == "opted_out" or lead.stage == "opted_out":
            pending = (
                db.query(FollowUpTask)
                .filter(FollowUpTask.lead_id == lead.id, FollowUpTask.status == "pending")
                .all()
            )
            for t in pending:
                t.status = "skipped_opt_out"
                t.decision_reason = "Blocked by autonomous engine: lead has opted out."
                skipped_opt_out_count += 1
            continue

        # 2. Already converted -> stop sales pursuit
        if lead.stage == "converted":
            continue

        # 3. Check existing follow-up history
        existing_tasks = (
            db.query(FollowUpTask)
            .filter(FollowUpTask.lead_id == lead.id)
            .order_by(FollowUpTask.id.desc())
            .all()
        )
        sent_attempts = sum(1 for t in existing_tasks if t.status == "sent")
        has_pending = any(t.status == "pending" for t in existing_tasks)

        # 4. Stop-pursuit rule (cold / lost / max touches reached)
        if lead.stage == "lost" or sent_attempts >= MAX_FOLLOWUP_ATTEMPTS:
            if lead.stage not in {"lost", "opted_out", "converted"}:
                lead.stage = "lost"
                lead.disposition = "stopped_max_touches"
                lead.lost_reason = f"Autonomous stop-pursuit after {sent_attempts} unanswered follow-ups."
            continue

        # 5. Human Escalation check
        if lead.needs_human_escalation:
            already_escalated = any(t.status == "escalated" for t in existing_tasks)
            if not already_escalated:
                task = FollowUpTask(
                    lead_id=lead.id,
                    channel="human_ae",
                    scheduled_for=now,
                    status="escalated",
                    attempt_number=sent_attempts + 1,
                    message_draft=_build_followup_message(lead, sent_attempts + 1, "human_ae"),
                    context_summary=lead.summary or "",
                    decision_reason=lead.escalation_reason or "Escalated to human Account Executive.",
                    executed_at=now,
                )
                db.add(task)
                db.flush()
                escalated_count += 1
                created_or_updated.append({
                    "task_id": task.id,
                    "lead_id": lead.id,
                    "lead_name": lead.name,
                    "channel": task.channel,
                    "status": task.status,
                    "decision_reason": task.decision_reason,
                })
            continue

        # 6. If pending task exists and execute_immediately is True, dispatch it
        if has_pending:
            if execute_immediately:
                for t in existing_tasks:
                    if t.status == "pending":
                        t.status = "sent"
                        t.executed_at = now
                        sent_count += 1
                        created_or_updated.append({
                            "task_id": t.id,
                            "lead_id": lead.id,
                            "lead_name": lead.name,
                            "channel": t.channel,
                            "status": t.status,
                            "decision_reason": t.decision_reason,
                        })
            continue

        # 7. Decide timing & channel for leads needing next touch
        if lead.stage in {"engaged", "qualified", "proposal"} or (lead.touch_count or 0) > 0:
            score = lead.qualification_score or 20
            if score >= 65:
                delay_hours = 4
                reason = f"High-intent qualified lead (score {score}/100) without booking; rapid 4h follow-up."
            elif score >= 40:
                delay_hours = 24
                reason = f"Warm/undecided lead (score {score}/100); 24h consultative nurture with pilot context."
            else:
                delay_hours = 48
                reason = f"Early-stage lead (score {score}/100); 48h lightweight discovery check-in."

            channel = _choose_channel(lead)
            attempt = sent_attempts + 1
            draft = _build_followup_message(lead, attempt, channel)
            status = "sent" if execute_immediately else "pending"

            task = FollowUpTask(
                lead_id=lead.id,
                channel=channel,
                scheduled_for=now if execute_immediately else now + timedelta(hours=delay_hours),
                status=status,
                attempt_number=attempt,
                message_draft=draft,
                context_summary=lead.summary or "",
                decision_reason=reason,
                executed_at=now if execute_immediately else None,
            )
            db.add(task)
            db.flush()
            if execute_immediately:
                sent_count += 1
            else:
                scheduled_count += 1
            created_or_updated.append({
                "task_id": task.id,
                "lead_id": lead.id,
                "lead_name": lead.name,
                "channel": task.channel,
                "status": task.status,
                "decision_reason": task.decision_reason,
            })

    db.commit()
    return {
        "evaluated_leads": len(leads),
        "scheduled_count": scheduled_count,
        "sent_count": sent_count,
        "skipped_opt_out_count": skipped_opt_out_count,
        "escalated_count": escalated_count,
        "tasks": created_or_updated,
    }
