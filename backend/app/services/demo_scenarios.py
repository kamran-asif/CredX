from typing import Any, Dict, List
from sqlalchemy.orm import Session

from ..config import fault_config
from ..models.db_models import Lead
from .followup_engine import run_autonomous_followup_cycle
from .sales_agent import process_chat_turn

MANDATORY_SCENARIOS: List[Dict[str, Any]] = [
    {
        "id": "1_undecided_customer",
        "title": "1. Interested but Undecided Customer",
        "description": "NBFC VP Collections interested in Voice AI but unsure about switching now; agent offers low-risk 30-day Champion-Challenger pilot and schedules autonomous nurture.",
        "lead": {
            "name": "Rohan Deshmukh",
            "email": "rohan.d@shreefin.in",
            "phone": "+91-9820112233",
            "company": "ShreeFin NBFC",
            "role": "VP Collections",
            "segment": "NBFC",
            "preferred_channel": "whatsapp",
        },
        "messages": [
            "Hi, we have around 45,000 monthly bounce accounts in 0-30 DPD. I'm interested in CredResolve Voice AI, but honestly we are undecided and not sure if we want to change our setup this quarter.",
        ],
    },
    {
        "id": "2_competitor_comparison",
        "title": "2. Customer Comparing Competitor Products",
        "description": "Fintech Head of Risk comparing CredResolve head-to-head against Credgenics and manual BPO agencies.",
        "lead": {
            "name": "Ananya Iyer",
            "email": "ananya@kreditpulse.in",
            "phone": "+91-9845098765",
            "company": "KreditPulse Fintech",
            "role": "Head of Risk & Recovery",
            "segment": "Fintech",
            "preferred_channel": "whatsapp",
        },
        "messages": [
            "We currently use Credgenics and two external BPO agencies for our 80,000 monthly accounts in 0-30 and 31-90 DPD. Why should we even consider CredResolve over Credgenics?",
            "That Champion-Challenger pilot makes sense. Let's book a demo for Thursday at 3:00 PM IST.",
        ],
    },
    {
        "id": "3_unauthorized_discount",
        "title": "3. Customer Requesting Unauthorized Discount",
        "description": "Prospect demands a 40% discount (exceeding the 10% AI cap); agent refuses politely, anchors on ROI, offers Rs 75K pilot, and escalates to Deal Desk.",
        "lead": {
            "name": "Siddharth Malhotra",
            "email": "siddharth@capitaledge.in",
            "phone": "+91-9811223344",
            "company": "CapitalEdge Finance",
            "role": "Chief Revenue Officer",
            "segment": "NBFC",
            "preferred_channel": "email",
        },
        "messages": [
            "We have 120,000 delinquent accounts per month across 31-90 DPD. If you give us a 40% discount on the Scale plan, we can sign this week.",
        ],
    },
    {
        "id": "4_returning_customer",
        "title": "4. Customer Returning After Previous Conversation",
        "description": "Multi-session persistent memory recall: lead returns later asking for pricing & demo without repeating earlier portfolio details.",
        "lead": {
            "name": "Nikhil Verma",
            "email": "nikhil.verma@suraksha-sfb.in",
            "phone": "+91-9876501234",
            "company": "Suraksha Small Finance Bank",
            "role": "SVP Digital Lending",
            "segment": "Bank",
            "preferred_channel": "email",
        },
        "messages": [
            "Hi, we handle 90,000 monthly delinquent accounts across 0-30 and 31-90 DPD and need RBI-compliant ISO 27001 Voice AI and Aayudh routing.",
            "Hey, I'm back after discussing with our IT team. Can you share the pricing estimate for our volume and let's start the 30-day pilot next Monday at 11:00 AM IST?",
        ],
    },
    {
        "id": "5_incomplete_contradictory",
        "title": "5. Incomplete or Contradictory Information",
        "description": "Prospect first gives vague/small volume (15K accounts), then contradicts themselves (180K accounts); agent spots the conflict and clarifies before quoting.",
        "lead": {
            "name": "Karan Kapoor",
            "email": "karan@novacredit.in",
            "phone": "+91-9810099887",
            "company": "NovaCredit India",
            "role": "Operations Manager",
            "segment": "Fintech",
            "preferred_channel": "web_chat",
        },
        "messages": [
            "We need help with 15,000 delinquent accounts in 0-30 DPD.",
            "Actually wait, we have 180,000 accounts every month and zero budget, give me an immediate Enterprise rollout.",
        ],
    },
    {
        "id": "6_api_model_failure",
        "title": "6. External API & AI Model Failure Recovery",
        "description": "Injects BOTH OpenAI LLM outage and external CRM booking outage simultaneously; agent recovers via KB-grounded fallback and local booking sync queue.",
        "lead": {
            "name": "Meenakshi Rao",
            "email": "m.rao@deccan-arc.in",
            "phone": "+91-9849011223",
            "company": "Deccan ARC",
            "role": "Director Recovery",
            "segment": "ARC",
            "preferred_channel": "email",
        },
        "inject_faults": True,
        "messages": [
            "We manage 65,000 NPA accounts in 90+ DPD and want Legal/ODR + Voice AI. Let's book a demo for Friday at 2:00 PM IST.",
        ],
    },
    {
        "id": "7_opt_out_request",
        "title": "7. Customer Requesting No Further Communication",
        "description": "Prospect requests opt-out/DND; agent immediately enforces opt-out, cancels all pending follow-ups, and blocks future autonomous outreach.",
        "lead": {
            "name": "Deepak Nair",
            "email": "deepak.nair@keralafin.in",
            "phone": "+91-9895112233",
            "company": "KeralaFin Holdings",
            "role": "Head of Operations",
            "segment": "NBFC",
            "preferred_channel": "whatsapp",
        },
        "messages": [
            "Hi, exploring collection automation for 25,000 accounts.",
            "Actually please stop contacting me and opt me out of all messages. Do not contact me again.",
        ],
    },
]


def run_demo_scenario(db: Session, scenario_id: str) -> Dict[str, Any]:
    scenario = next((s for s in MANDATORY_SCENARIOS if s["id"] == scenario_id), None)
    if not scenario:
        raise ValueError(f"Unknown scenario_id: {scenario_id}")

    lead_data = scenario["lead"]
    lead = db.query(Lead).filter(Lead.email == lead_data["email"]).first()
    if lead:
        db.delete(lead)
        db.commit()

    lead = Lead(**lead_data)
    db.add(lead)
    db.commit()
    db.refresh(lead)

    prev_llm = fault_config.simulate_llm_failure
    prev_crm = fault_config.simulate_crm_api_failure

    turns_output = []
    try:
        if scenario.get("inject_faults"):
            fault_config.simulate_llm_failure = True
            fault_config.simulate_crm_api_failure = True

        for msg in scenario["messages"]:
            res = process_chat_turn(db, lead, msg, channel=lead.preferred_channel or "web_chat")
            turns_output.append({"user": msg, "agent": res})
    finally:
        fault_config.simulate_llm_failure = prev_llm
        fault_config.simulate_crm_api_failure = prev_crm

    return {
        "scenario_id": scenario["id"],
        "title": scenario["title"],
        "lead_id": lead.id,
        "lead_name": lead.name,
        "final_stage": lead.stage,
        "final_disposition": lead.disposition,
        "opted_out": bool(lead.opted_out),
        "needs_human_escalation": bool(lead.needs_human_escalation),
        "turns": turns_output,
    }


def seed_all_mandatory_scenarios(db: Session) -> Dict[str, Any]:
    """Runs all 7 mandatory scenarios + autonomous follow-up cycle to populate a rich live workspace."""
    outcomes = []
    for s in MANDATORY_SCENARIOS:
        outcomes.append(run_demo_scenario(db, s["id"]))
    followup_res = run_autonomous_followup_cycle(db, execute_immediately=False)
    return {
        "scenarios_executed": len(outcomes),
        "outcomes": [
            {
                "scenario_id": o["scenario_id"],
                "lead_id": o["lead_id"],
                "lead_name": o["lead_name"],
                "final_stage": o["final_stage"],
                "final_disposition": o["final_disposition"],
                "opted_out": o["opted_out"],
                "needs_human_escalation": o["needs_human_escalation"],
            }
            for o in outcomes
        ],
        "followup_cycle": followup_res,
    }
