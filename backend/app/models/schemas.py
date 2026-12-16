from datetime import datetime
from typing import Any, Dict, List, Optional
from pydantic import BaseModel, Field


class LeadCreate(BaseModel):
    name: str = Field(..., min_length=1, max_length=120)
    email: Optional[str] = None
    phone: Optional[str] = None
    company: Optional[str] = None
    role: Optional[str] = None
    segment: str = "NBFC"
    preferred_channel: str = "web_chat"
    monthly_delinquent_accounts: Optional[int] = None
    target_buckets: Optional[str] = None
    current_vendor: Optional[str] = None


class ChatRequest(BaseModel):
    lead_id: int
    message: str = Field(..., min_length=1)
    channel: str = "web_chat"
    conversation_id: Optional[int] = None


class ChatResponse(BaseModel):
    conversation_id: int
    lead_id: int
    reply: str
    intent: str
    sentiment: str
    sentiment_score: float
    qualification_score: int
    conversion_probability: float
    stage: str
    disposition: str
    model_used: str
    latency_ms: int
    cost_usd: float
    fallback_triggered: bool
    tool_calls: List[Dict[str, Any]] = []
    rag_sources: List[str] = []
    guardrail_flags: List[str] = []
    opted_out: bool = False
    needs_human_escalation: bool = False
    human_takeover: bool = False


class HumanTakeoverRequest(BaseModel):
    active: bool
    ae_name: str = "Rahul Sharma (Senior AE)"


class HumanReplyRequest(BaseModel):
    message: str = Field(..., min_length=1)
    ae_name: str = "Rahul Sharma (Senior AE)"


class DirectSlotBookingRequest(BaseModel):
    booking_type: str = "demo"  # demo, pilot, callback
    scheduled_for: str = Field(..., min_length=2)
    notes: str = ""


class DirectOptOutRequest(BaseModel):
    reason: str = "Unsubscribed via chat privacy control"


class FaultConfigUpdate(BaseModel):
    simulate_llm_failure: Optional[bool] = None
    simulate_crm_api_failure: Optional[bool] = None
    simulate_high_latency_ms: Optional[int] = None
    force_fallback_mode: Optional[bool] = None


class FollowUpTriggerResponse(BaseModel):
    evaluated_leads: int
    scheduled_count: int
    sent_count: int
    skipped_opt_out_count: int
    escalated_count: int
    tasks: List[Dict[str, Any]]


class DemoScenarioRunRequest(BaseModel):
    scenario_id: str
