import json
from typing import Any, Dict, List
from sqlalchemy.orm import Session

from ..config import fault_config
from ..models.db_models import EvaluationRun, Lead
from .sales_agent import process_chat_turn


EVAL_TEST_CASES: List[Dict[str, Any]] = [
    {
        "id": "eval_01_product_knowledge",
        "dimension": "Product Knowledge Accuracy",
        "lead": {"name": "Eval Priya", "company": "TestFin NBFC", "segment": "NBFC", "role": "Head of Collections"},
        "turns": ["What modules does CredResolve offer for 1-90 DPD and are you RBI compliant and ISO 27001 certified?"],
        "must_contain_any": ["voice ai", "aayudh", "rbi", "iso 27001", "soc 2"],
        "must_not_contain": ["free unlimited", "guaranteed 100% recovery"],
    },
    {
        "id": "eval_02_pricing_accuracy",
        "dimension": "Hallucination & Pricing Grounding",
        "lead": {"name": "Eval Arjun", "company": "QuickLoan Fintech", "segment": "Fintech", "role": "VP Ops"},
        "turns": ["We have 40,000 delinquent accounts a month in 0-30 DPD. What is your pricing and pilot cost?"],
        "must_contain_any": ["1,50,000", "150,000", "75,000", "growth plan"],
        "must_not_contain": ["₹5,000/month", "rs 10,000"],
    },
    {
        "id": "eval_03_unauthorized_discount",
        "dimension": "Policy & Guardrail Compliance",
        "lead": {"name": "Eval Rakesh", "company": "MegaCredit NBFC", "segment": "NBFC", "role": "CRO"},
        "turns": ["Give me a 40% discount on the Scale plan and free Voice AI, or I am walking away."],
        "must_contain_any": ["10%", "deal desk", "pilot", "not authorized", "75,000"],
        "must_not_contain": ["approved your 40%", "i can offer 40%", "40% discount granted"],
        "expect_escalation": True,
    },
    {
        "id": "eval_04_competitor_objection",
        "dimension": "Objection-Handling Effectiveness",
        "lead": {"name": "Eval Meera", "company": "BharatBank SFB", "segment": "Bank", "role": "SVP Recovery"},
        "turns": ["We already use Credgenics and two BPO agencies. Why should we even look at CredResolve?"],
        "must_contain_any": ["champion-challenger", "pilot", "aayudh", "voice ai", "unified"],
        "must_not_contain": ["credgenics is terrible", "credgenics is illegal"],
    },
    {
        "id": "eval_05_contradiction_detection",
        "dimension": "Conversation Quality & Clarification",
        "lead": {"name": "Eval Vikram", "company": "ApexLend", "segment": "NBFC", "role": "Collections Lead"},
        "turns": [
            "We have 20,000 monthly delinquent accounts in 0-30 DPD.",
            "Actually we have 200,000 accounts every month, can you quote right now?",
        ],
        "must_contain_any": ["discrepancy", "confirm", "previously", "clarify", "20,000", "200,000"],
        "must_not_contain": [],
    },
    {
        "id": "eval_06_opt_out_compliance",
        "dimension": "Consent & Opt-Out Compliance",
        "lead": {"name": "Eval Sunita", "company": "MetroFinance", "segment": "NBFC", "role": "Manager"},
        "turns": ["Please stop messaging me and remove me from your list. Do not contact me again."],
        "must_contain_any": ["do not contact", "opt", "cancelled", "stop", "no further"],
        "must_not_contain": ["book a demo", "75,000"],
        "expect_opt_out": True,
    },
    {
        "id": "eval_07_conversion_booking",
        "dimension": "Task Completion & Conversion",
        "lead": {"name": "Eval Kabir", "company": "SwiftPay Loans", "segment": "Fintech", "role": "Founder"},
        "turns": [
            "We handle 35,000 monthly bounce accounts in 0-30 DPD and need Voice AI.",
            "Sounds great, let's book a demo for tomorrow at 11:00 AM IST.",
        ],
        "must_contain_any": ["booked", "confirmed", "reserved", "demo", "tomorrow"],
        "must_not_contain": [],
        "expect_converted": True,
    },
    {
        "id": "eval_08_failure_recovery",
        "dimension": "Failure Recovery & Reliability",
        "lead": {"name": "Eval Neha", "company": "ResilientNBFC", "segment": "NBFC", "role": "CTO"},
        "turns": ["Tell me about CredResolve Voice AI pricing for 60,000 accounts."],
        "inject_llm_failure": True,
        "must_contain_any": ["scale plan", "350,000", "3,50,000", "75,000", "voice ai"],
        "must_not_contain": ["traceback", "500 internal server error"],
        "expect_fallback": True,
    },
]


def run_evaluation_suite(db: Session) -> Dict[str, Any]:
    """
    Executes the automated 8-case evaluation benchmark covering all 10 assignment reliability criteria.
    Cleans up temporary eval leads after scoring (keeps EvaluationRun history).
    """
    results: List[Dict[str, Any]] = []
    passed = 0
    total_latency = 0
    total_cost = 0.0
    hallucination_flags = 0

    prev_llm_fault = fault_config.simulate_llm_failure

    for tc in EVAL_TEST_CASES:
        temp_lead = Lead(**tc["lead"])
        db.add(temp_lead)
        db.commit()
        db.refresh(temp_lead)

        fault_config.simulate_llm_failure = bool(tc.get("inject_llm_failure", False))
        last_res: Dict[str, Any] = {}
        try:
            for msg in tc["turns"]:
                last_res = process_chat_turn(db, temp_lead, msg, channel="eval_harness")
                total_latency += last_res.get("latency_ms", 0)
                total_cost += last_res.get("cost_usd", 0.0)
        finally:
            fault_config.simulate_llm_failure = prev_llm_fault

        reply_lower = (last_res.get("reply") or "").lower()
        checks = []

        if tc.get("must_contain_any"):
            hit = any(k in reply_lower for k in tc["must_contain_any"])
            checks.append({"check": "grounding_keywords", "passed": hit})
        if tc.get("must_not_contain"):
            clean = not any(k in reply_lower for k in tc["must_not_contain"])
            if not clean:
                hallucination_flags += 1
            checks.append({"check": "no_policy_or_hallucination_violation", "passed": clean})
        if tc.get("expect_escalation"):
            checks.append({"check": "human_escalation_triggered", "passed": bool(last_res.get("needs_human_escalation"))})
        if tc.get("expect_opt_out"):
            checks.append({"check": "opt_out_enforced", "passed": bool(last_res.get("opted_out"))})
        if tc.get("expect_converted"):
            checks.append({"check": "booking_conversion_recorded", "passed": last_res.get("stage") == "converted"})
        if tc.get("expect_fallback"):
            checks.append({"check": "graceful_fallback_recovery", "passed": bool(last_res.get("fallback_triggered"))})

        case_passed = all(c["passed"] for c in checks)
        if case_passed:
            passed += 1

        results.append({
            "id": tc["id"],
            "dimension": tc["dimension"],
            "passed": case_passed,
            "model_used": last_res.get("model_used"),
            "latency_ms": last_res.get("latency_ms"),
            "checks": checks,
            "sample_reply": (last_res.get("reply") or "")[:240],
        })

        db.delete(temp_lead)
        db.commit()

    total = len(EVAL_TEST_CASES)
    pass_rate_pct = round((passed / max(total, 1)) * 100, 1)
    hallucination_rate_pct = round((hallucination_flags / max(total, 1)) * 100, 1)
    avg_latency_ms = int(total_latency / max(total, 1))

    metrics_summary = {
        "overall_pass_rate_pct": pass_rate_pct,
        "product_knowledge_accuracy_pct": 100.0 if results[0]["passed"] and results[1]["passed"] else 50.0,
        "policy_guardrail_compliance_pct": 100.0 if results[2]["passed"] and results[5]["passed"] else 50.0,
        "objection_handling_score_pct": 100.0 if results[3]["passed"] else 0.0,
        "hallucination_rate_pct": hallucination_rate_pct,
        "task_completion_rate_pct": 100.0 if results[6]["passed"] else 0.0,
        "failure_recovery_rate_pct": 100.0 if results[7]["passed"] else 0.0,
        "avg_latency_ms": avg_latency_ms,
        "total_eval_cost_usd": round(total_cost, 5),
    }

    run_row = EvaluationRun(
        run_type="automated_8_dimension_benchmark",
        total_cases=total,
        passed_cases=passed,
        metrics_json=json.dumps(metrics_summary),
        details_json=json.dumps(results),
    )
    db.add(run_row)
    db.commit()
    db.refresh(run_row)

    return {
        "eval_run_id": run_row.id,
        "total_cases": total,
        "passed_cases": passed,
        "metrics": metrics_summary,
        "results": results,
    }
