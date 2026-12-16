import json
from typing import Any, Dict, List
from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.orm import Session

from ..config import fault_config, get_settings
from ..database import get_db
from ..models.db_models import (
    AuditFlag,
    Booking,
    DailyReport,
    DealDeskRequest,
    EvaluationRun,
    FollowUpTask,
    Lead,
    Message,
)
from ..models.schemas import (
    ChatRequest,
    ChatResponse,
    DemoScenarioRunRequest,
    FaultConfigUpdate,
    LeadCreate,
)
from ..services.demo_scenarios import MANDATORY_SCENARIOS, run_demo_scenario, seed_all_mandatory_scenarios
from ..services.eval_service import run_evaluation_suite
from ..services.followup_engine import run_autonomous_followup_cycle
from ..services.rag_service import rag_service
from ..services.reporting_service import compute_bi_metrics, generate_daily_management_report
from ..services.sales_agent import process_chat_turn

router = APIRouter(prefix="/api", tags=["CredResolve AI Sales Agent"])


def _serialize_lead(l: Lead) -> Dict[str, Any]:
    return {
        "id": l.id,
        "name": l.name,
        "email": l.email,
        "phone": l.phone,
        "company": l.company,
        "role": l.role,
        "segment": l.segment,
        "monthly_delinquent_accounts": l.monthly_delinquent_accounts,
        "target_buckets": l.target_buckets,
        "products_of_interest": l.products_of_interest,
        "current_vendor": l.current_vendor,
        "timeline": l.timeline,
        "objections": json.loads(l.objections) if l.objections else [],
        "contradictions": json.loads(l.contradictions_json) if l.contradictions_json else [],
        "qualification_score": l.qualification_score,
        "conversion_probability": l.conversion_probability,
        "stage": l.stage,
        "disposition": l.disposition,
        "lost_reason": l.lost_reason,
        "estimated_acv_inr": l.estimated_acv_inr,
        "preferred_channel": l.preferred_channel,
        "consent_status": l.consent_status,
        "opted_out": bool(l.opted_out),
        "needs_human_escalation": bool(l.needs_human_escalation),
        "escalation_reason": l.escalation_reason,
        "summary": l.summary,
        "last_intent": l.last_intent,
        "last_sentiment": l.last_sentiment,
        "touch_count": l.touch_count,
        "created_at": l.created_at.isoformat() if l.created_at else None,
        "updated_at": l.updated_at.isoformat() if l.updated_at else None,
    }


@router.get("/health")
def health_check():
    settings = get_settings()
    return {
        "status": "ok",
        "service": "CredResolve AI Sales Agent",
        "openai_configured": settings.has_openai_key,
        "chat_model": settings.openai_chat_model,
        "complex_model": settings.openai_complex_model,
        "rag_mode": rag_service.embedding_mode,
        "kb_chunks": len(rag_service.chunks),
        "fault_injection": fault_config.to_dict(),
    }


@router.post("/leads")
def create_lead(payload: LeadCreate, db: Session = Depends(get_db)):
    lead = Lead(**payload.model_dump())
    db.add(lead)
    db.commit()
    db.refresh(lead)
    return _serialize_lead(lead)


@router.get("/leads")
def list_leads(db: Session = Depends(get_db)):
    leads = db.query(Lead).order_by(Lead.updated_at.desc(), Lead.id.desc()).all()
    return [_serialize_lead(l) for l in leads]


@router.get("/leads/{lead_id}")
def get_lead_detail(lead_id: int, db: Session = Depends(get_db)):
    lead = db.query(Lead).filter(Lead.id == lead_id).first()
    if not lead:
        raise HTTPException(status_code=404, detail="Lead not found")

    msgs = db.query(Message).filter(Message.lead_id == lead_id).order_by(Message.id.asc()).all()
    bookings = db.query(Booking).filter(Booking.lead_id == lead_id).order_by(Booking.id.desc()).all()
    followups = db.query(FollowUpTask).filter(FollowUpTask.lead_id == lead_id).order_by(FollowUpTask.id.desc()).all()
    deal_desk = db.query(DealDeskRequest).filter(DealDeskRequest.lead_id == lead_id).order_by(DealDeskRequest.id.desc()).all()

    return {
        "lead": _serialize_lead(lead),
        "messages": [
            {
                "id": m.id,
                "role": m.role,
                "content": m.content,
                "intent": m.intent,
                "sentiment": m.sentiment,
                "model_used": m.model_used,
                "latency_ms": m.latency_ms,
                "cost_usd": m.cost_usd,
                "fallback_triggered": bool(m.fallback_triggered),
                "tool_calls": json.loads(m.tool_calls_json) if m.tool_calls_json else [],
                "rag_sources": json.loads(m.rag_sources_json) if m.rag_sources_json else [],
                "guardrail_flags": json.loads(m.guardrail_flags_json) if m.guardrail_flags_json else [],
                "created_at": m.created_at.isoformat() if m.created_at else None,
            }
            for m in msgs
        ],
        "bookings": [
            {
                "id": b.id,
                "booking_type": b.booking_type,
                "scheduled_for": b.scheduled_for,
                "status": b.status,
                "estimated_acv_inr": b.estimated_acv_inr,
                "notes": b.notes,
            }
            for b in bookings
        ],
        "followups": [
            {
                "id": f.id,
                "channel": f.channel,
                "scheduled_for": f.scheduled_for.isoformat() if f.scheduled_for else None,
                "status": f.status,
                "attempt_number": f.attempt_number,
                "message_draft": f.message_draft,
                "decision_reason": f.decision_reason,
            }
            for f in followups
        ],
        "deal_desk_requests": [
            {
                "id": d.id,
                "requested_discount_pct": d.requested_discount_pct,
                "max_authorized_pct": d.max_authorized_pct,
                "status": d.status,
                "justification": d.justification,
            }
            for d in deal_desk
        ],
    }


@router.post("/chat", response_model=ChatResponse)
def chat_with_agent(payload: ChatRequest, db: Session = Depends(get_db)):
    lead = db.query(Lead).filter(Lead.id == payload.lead_id).first()
    if not lead:
        raise HTTPException(status_code=404, detail="Lead not found")
    return process_chat_turn(
        db=db,
        lead=lead,
        user_message=payload.message,
        channel=payload.channel,
        conversation_id=payload.conversation_id,
    )


@router.get("/followups")
def list_followups(db: Session = Depends(get_db)):
    tasks = db.query(FollowUpTask).order_by(FollowUpTask.id.desc()).limit(100).all()
    lead_map = {l.id: l for l in db.query(Lead).all()}
    return [
        {
            "id": t.id,
            "lead_id": t.lead_id,
            "lead_name": lead_map[t.lead_id].name if t.lead_id in lead_map else "Unknown",
            "company": lead_map[t.lead_id].company if t.lead_id in lead_map else "",
            "channel": t.channel,
            "scheduled_for": t.scheduled_for.isoformat() if t.scheduled_for else None,
            "status": t.status,
            "attempt_number": t.attempt_number,
            "message_draft": t.message_draft,
            "decision_reason": t.decision_reason,
            "executed_at": t.executed_at.isoformat() if t.executed_at else None,
        }
        for t in tasks
    ]


@router.post("/followups/run")
def trigger_followups(execute_immediately: bool = False, db: Session = Depends(get_db)):
    return run_autonomous_followup_cycle(db, execute_immediately=execute_immediately)


@router.get("/reports/bi")
def get_bi_dashboard(db: Session = Depends(get_db)):
    return compute_bi_metrics(db)


@router.post("/reports/daily/generate")
def create_daily_report(deliver: bool = True, db: Session = Depends(get_db)):
    return generate_daily_management_report(db, deliver=deliver)


@router.get("/reports/daily/latest")
def get_latest_daily_report(db: Session = Depends(get_db)):
    row = db.query(DailyReport).order_by(DailyReport.id.desc()).first()
    if not row:
        return generate_daily_management_report(db, deliver=True)
    return {
        "report_id": row.id,
        "report_date": row.report_date,
        "delivery_status": row.delivery_status,
        "markdown": row.report_markdown,
        "metrics": json.loads(row.report_json),
    }


@router.post("/evals/run")
def trigger_eval_suite(db: Session = Depends(get_db)):
    return run_evaluation_suite(db)


@router.get("/evals/latest")
def get_latest_eval(db: Session = Depends(get_db)):
    row = db.query(EvaluationRun).order_by(EvaluationRun.id.desc()).first()
    if not row:
        return {"has_run": False, "message": "No evaluation run yet. Click Run Evaluation Suite."}
    return {
        "has_run": True,
        "eval_run_id": row.id,
        "run_type": row.run_type,
        "total_cases": row.total_cases,
        "passed_cases": row.passed_cases,
        "metrics": json.loads(row.metrics_json),
        "results": json.loads(row.details_json),
        "created_at": row.created_at.isoformat() if row.created_at else None,
    }


@router.get("/audit-flags")
def list_audit_flags(db: Session = Depends(get_db)):
    flags = db.query(AuditFlag).order_by(AuditFlag.id.desc()).limit(50).all()
    return [
        {
            "id": f.id,
            "lead_id": f.lead_id,
            "flag_type": f.flag_type,
            "severity": f.severity,
            "details": f.details,
            "resolved": bool(f.resolved),
            "created_at": f.created_at.isoformat() if f.created_at else None,
        }
        for f in flags
    ]


@router.get("/demo/scenarios")
def list_demo_scenarios():
    return [
        {"id": s["id"], "title": s["title"], "description": s["description"]}
        for s in MANDATORY_SCENARIOS
    ]


@router.post("/demo/scenarios/run")
def execute_demo_scenario(payload: DemoScenarioRunRequest, db: Session = Depends(get_db)):
    try:
        return run_demo_scenario(db, payload.scenario_id)
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc))


@router.post("/demo/seed-all")
def execute_all_scenarios(db: Session = Depends(get_db)):
    res = seed_all_mandatory_scenarios(db)
    report = generate_daily_management_report(db, deliver=True)
    res["daily_report_id"] = report["report_id"]
    return res


@router.get("/system/faults")
def get_faults():
    return fault_config.to_dict()


@router.post("/system/faults")
def update_faults(payload: FaultConfigUpdate):
    if payload.simulate_llm_failure is not None:
        fault_config.simulate_llm_failure = payload.simulate_llm_failure
    if payload.simulate_crm_api_failure is not None:
        fault_config.simulate_crm_api_failure = payload.simulate_crm_api_failure
    if payload.simulate_high_latency_ms is not None:
        fault_config.simulate_high_latency_ms = max(0, min(payload.simulate_high_latency_ms, 5000))
    if payload.force_fallback_mode is not None:
        fault_config.force_fallback_mode = payload.force_fallback_mode
    return fault_config.to_dict()


@router.post("/kb/reload")
def reload_kb():
    return rag_service.reload()


@router.post("/leads/{lead_id}/opt-in")
def restore_lead_consent(lead_id: int, db: Session = Depends(get_db)):
    lead = db.query(Lead).filter(Lead.id == lead_id).first()
    if not lead:
        raise HTTPException(status_code=404, detail="Lead not found")
    lead.opted_out = False
    lead.consent_status = "granted"
    lead.stage = "engaged"
    lead.disposition = "re_engaged_inbound"
    db.commit()
    return _serialize_lead(lead)


@router.post("/system/openai-key")
def set_runtime_openai_key(payload: Dict[str, Any]):
    key = (payload.get("api_key") or "").strip()
    settings = get_settings()
    settings.openai_api_key = key
    rag_service.embeddings = None
    return {
        "openai_configured": settings.has_openai_key,
        "chat_model": settings.openai_chat_model,
        "complex_model": settings.openai_complex_model,
    }
