from datetime import datetime, timezone
from sqlalchemy import (
    Boolean,
    Column,
    DateTime,
    Float,
    ForeignKey,
    Integer,
    String,
    Text,
)
from sqlalchemy.orm import relationship

from ..database import Base


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


class Lead(Base):
    __tablename__ = "leads"

    id = Column(Integer, primary_key=True, index=True)
    name = Column(String(120), nullable=False)
    email = Column(String(180), nullable=True, index=True)
    phone = Column(String(40), nullable=True, index=True)
    company = Column(String(180), nullable=True)
    role = Column(String(120), nullable=True)
    segment = Column(String(80), default="NBFC")  # NBFC, Bank, Fintech, ARC, Unknown

    # Qualification & discovery fields
    monthly_delinquent_accounts = Column(Integer, nullable=True)
    portfolio_aum_cr = Column(Float, nullable=True)
    target_buckets = Column(String(160), nullable=True)  # e.g. "0-30 DPD, 31-90 DPD"
    products_of_interest = Column(String(255), nullable=True)  # comma-separated product IDs
    current_vendor = Column(String(120), nullable=True)
    budget_inr_monthly = Column(Integer, nullable=True)
    timeline = Column(String(80), nullable=True)
    pain_points = Column(Text, nullable=True)
    objections = Column(Text, nullable=True)  # JSON list of objections
    contradictions_json = Column(Text, nullable=True)  # JSON list of detected contradictions

    # Scoring & funnel state
    qualification_score = Column(Integer, default=15)  # 0-100
    conversion_probability = Column(Float, default=0.15)  # 0.0-1.0
    stage = Column(String(40), default="new")  # new, engaged, qualified, proposal, converted, lost, opted_out
    disposition = Column(String(60), default="new_lead")
    lost_reason = Column(String(160), nullable=True)
    estimated_acv_inr = Column(Integer, nullable=True)

    # Consent & escalation
    preferred_channel = Column(String(30), default="web_chat")  # web_chat, whatsapp, email, voice
    consent_status = Column(String(30), default="granted")  # granted, opted_out
    opted_out = Column(Boolean, default=False)
    opt_out_reason = Column(String(200), nullable=True)
    opt_out_at = Column(DateTime, nullable=True)

    needs_human_escalation = Column(Boolean, default=False)
    escalation_reason = Column(Text, nullable=True)
    human_takeover = Column(Boolean, default=False)
    assigned_ae = Column(String(120), nullable=True)

    # Persistent memory summary
    summary = Column(Text, nullable=True)
    last_intent = Column(String(80), nullable=True)
    last_sentiment = Column(String(40), nullable=True)
    touch_count = Column(Integer, default=0)

    created_at = Column(DateTime, default=utcnow)
    updated_at = Column(DateTime, default=utcnow, onupdate=utcnow)

    conversations = relationship("Conversation", back_populates="lead", cascade="all, delete-orphan")
    messages = relationship("Message", back_populates="lead", cascade="all, delete-orphan")
    bookings = relationship("Booking", back_populates="lead", cascade="all, delete-orphan")
    followups = relationship("FollowUpTask", back_populates="lead", cascade="all, delete-orphan")


class Conversation(Base):
    __tablename__ = "conversations"

    id = Column(Integer, primary_key=True, index=True)
    lead_id = Column(Integer, ForeignKey("leads.id"), nullable=False, index=True)
    channel = Column(String(30), default="web_chat")
    status = Column(String(30), default="active")  # active, closed, escalated, opted_out
    created_at = Column(DateTime, default=utcnow)
    updated_at = Column(DateTime, default=utcnow, onupdate=utcnow)

    lead = relationship("Lead", back_populates="conversations")
    messages = relationship("Message", back_populates="conversation", cascade="all, delete-orphan")


class Message(Base):
    __tablename__ = "messages"

    id = Column(Integer, primary_key=True, index=True)
    conversation_id = Column(Integer, ForeignKey("conversations.id"), nullable=False, index=True)
    lead_id = Column(Integer, ForeignKey("leads.id"), nullable=False, index=True)
    role = Column(String(20), nullable=False)  # user, assistant, human_agent, system
    sender_label = Column(String(120), nullable=True)
    content = Column(Text, nullable=False)

    # Analytics & AI telemetry
    intent = Column(String(80), nullable=True)
    sentiment = Column(String(40), nullable=True)
    sentiment_score = Column(Float, nullable=True)  # -1.0 to 1.0
    model_used = Column(String(80), nullable=True)
    prompt_tokens = Column(Integer, default=0)
    completion_tokens = Column(Integer, default=0)
    latency_ms = Column(Integer, default=0)
    cost_usd = Column(Float, default=0.0)
    tool_calls_json = Column(Text, nullable=True)
    rag_sources_json = Column(Text, nullable=True)
    fallback_triggered = Column(Boolean, default=False)
    guardrail_flags_json = Column(Text, nullable=True)

    created_at = Column(DateTime, default=utcnow)

    conversation = relationship("Conversation", back_populates="messages")
    lead = relationship("Lead", back_populates="messages")


class Booking(Base):
    __tablename__ = "bookings"

    id = Column(Integer, primary_key=True, index=True)
    lead_id = Column(Integer, ForeignKey("leads.id"), nullable=False, index=True)
    booking_type = Column(String(40), nullable=False)  # demo, pilot, callback
    scheduled_for = Column(String(80), nullable=False)
    products_of_interest = Column(String(255), nullable=True)
    estimated_acv_inr = Column(Integer, nullable=True)
    notes = Column(Text, nullable=True)
    status = Column(String(30), default="confirmed")  # confirmed, pending_crm_sync, cancelled
    created_at = Column(DateTime, default=utcnow)

    lead = relationship("Lead", back_populates="bookings")


class FollowUpTask(Base):
    __tablename__ = "followup_tasks"

    id = Column(Integer, primary_key=True, index=True)
    lead_id = Column(Integer, ForeignKey("leads.id"), nullable=False, index=True)
    channel = Column(String(30), nullable=False)  # whatsapp, email, voice, human_ae
    scheduled_for = Column(DateTime, nullable=False)
    status = Column(String(30), default="pending")  # pending, sent, cancelled, skipped_opt_out, escalated
    attempt_number = Column(Integer, default=1)
    message_draft = Column(Text, nullable=False)
    context_summary = Column(Text, nullable=True)
    decision_reason = Column(Text, nullable=True)
    executed_at = Column(DateTime, nullable=True)
    created_at = Column(DateTime, default=utcnow)

    lead = relationship("Lead", back_populates="followups")


class DealDeskRequest(Base):
    __tablename__ = "deal_desk_requests"

    id = Column(Integer, primary_key=True, index=True)
    lead_id = Column(Integer, ForeignKey("leads.id"), nullable=False, index=True)
    requested_discount_pct = Column(Float, nullable=False)
    max_authorized_pct = Column(Float, default=10.0)
    justification = Column(Text, nullable=True)
    status = Column(String(30), default="pending_approval")
    created_at = Column(DateTime, default=utcnow)


class EvaluationRun(Base):
    __tablename__ = "evaluation_runs"

    id = Column(Integer, primary_key=True, index=True)
    run_type = Column(String(40), default="automated_suite")
    total_cases = Column(Integer, default=0)
    passed_cases = Column(Integer, default=0)
    metrics_json = Column(Text, nullable=False)
    details_json = Column(Text, nullable=False)
    created_at = Column(DateTime, default=utcnow)


class AuditFlag(Base):
    __tablename__ = "audit_flags"

    id = Column(Integer, primary_key=True, index=True)
    lead_id = Column(Integer, ForeignKey("leads.id"), nullable=True, index=True)
    message_id = Column(Integer, ForeignKey("messages.id"), nullable=True)
    flag_type = Column(String(60), nullable=False)  # unauthorized_discount, fallback_recovery, contradiction, hallucination_risk, opt_out_compliance
    severity = Column(String(20), default="medium")  # low, medium, high
    details = Column(Text, nullable=False)
    resolved = Column(Boolean, default=False)
    created_at = Column(DateTime, default=utcnow)


class DailyReport(Base):
    __tablename__ = "daily_reports"

    id = Column(Integer, primary_key=True, index=True)
    report_date = Column(String(20), nullable=False, index=True)
    report_markdown = Column(Text, nullable=False)
    report_json = Column(Text, nullable=False)
    delivery_status = Column(String(60), default="saved_locally")
    created_at = Column(DateTime, default=utcnow)
