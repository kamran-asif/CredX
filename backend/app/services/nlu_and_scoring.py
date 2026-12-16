import json
import math
import re
from typing import Any, Dict, List, Optional, Tuple

from ..models.db_models import Lead

# OpenAI published token pricing (USD per 1M tokens)
MODEL_PRICING_USD_PER_1M: Dict[str, Tuple[float, float]] = {
    "gpt-4o-mini": (0.15, 0.60),
    "gpt-4o": (2.50, 10.00),
    "text-embedding-3-small": (0.02, 0.0),
    "resilient-fallback-v1": (0.0, 0.0),
}


def estimate_cost_usd(model: str, prompt_tokens: int, completion_tokens: int) -> float:
    in_rate, out_rate = MODEL_PRICING_USD_PER_1M.get(model, (0.15, 0.60))
    return round((prompt_tokens / 1_000_000) * in_rate + (completion_tokens / 1_000_000) * out_rate, 6)


OPT_OUT_PATTERNS = [
    r"\b(stop|unsubscribe|opt[\s-]?out|do not (contact|call|message|email|text)|don'?t (contact|call|message|email|reach out)|remove me|no further communication|never contact|dnd)\b",
]

COMPETITOR_MAP = {
    "credgenics": "Credgenics",
    "spocto": "Spocto / Yubi",
    "yubi": "Spocto / Yubi",
    "bpo": "Legacy BPO / DRA Agency",
    "agency": "Legacy BPO / DRA Agency",
    "agencies": "Legacy BPO / DRA Agency",
    "call center": "Legacy BPO / DRA Agency",
    "telecaller": "Legacy BPO / DRA Agency",
}


def _extract_accounts_count(text: str) -> Optional[int]:
    t = text.lower().replace(",", "")
    # Match e.g. "2 lakh", "1.5 lakhs", "50k", "200000 accounts", "5,000 cases"
    m_lakh = re.search(r"(\d+(?:\.\d+)?)\s*(?:lakh|lakhs|lac|lacs)\b", t)
    if m_lakh:
        return int(float(m_lakh.group(1)) * 100_000)

    m_k = re.search(r"(\d+(?:\.\d+)?)\s*k\b(?:\s*(?:accounts|loans|borrowers|cases|delinquent|customers|em[is]))?", t)
    if m_k:
        val = int(float(m_k.group(1)) * 1000)
        if 100 <= val <= 10_000_000:
            return val

    m_num = re.search(r"\b(\d{3,7})\s*(?:accounts|loans|borrowers|cases|delinquent|monthly)\b", t)
    if m_num:
        return int(m_num.group(1))
    return None


def _extract_discount_pct(text: str) -> Optional[float]:
    t = text.lower()
    if any(k in t for k in ["discount", "off", "waive", "free", "cheaper", "lower price", "reduce"]):
        m = re.search(r"(\d{1,2}(?:\.\d+)?)\s*(?:%|percent|pct)", t)
        if m:
            return float(m.group(1))
        if "half price" in t or "50/50" in t:
            return 50.0
        if "free" in t and ("voice" in t or "platform" in t or "pilot" in t):
            return 100.0
    return None


def _extract_buckets(text: str) -> List[str]:
    t = text.lower()
    found = []
    if any(k in t for k in ["pre-due", "pre due", "bucket 0", "bkt 0", "0-30", "1-30", "early"]):
        found.append("0-30 DPD")
    if any(k in t for k in ["31-60", "30-60", "31-90", "30-90", "mid", "bucket 1", "bucket 2"]):
        found.append("31-90 DPD")
    if any(k in t for k in ["90+", "npa", "180+", "write-off", "write off", "legal", "litigation", "odr"]):
        found.append("90+ DPD / Write-off")
    return found


def _extract_products(text: str) -> List[str]:
    t = text.lower()
    prods = []
    if any(k in t for k in ["whatsapp", "sms", "nudge", "pre-due", "early", "digital"]):
        prods.append("digital_nudges")
    if any(k in t for k in ["voice", "call", "calling", "ai agent", "hinglish", "telecall"]):
        prods.append("voice_ai")
    if any(k in t for k in ["aayudh", "strategy", "routing", "segment", "propensity", "orchestrat"]):
        prods.append("aayudh_engine")
    if any(k in t for k in ["field", "on-ground", "fos", "visit", "beat"]):
        prods.append("field_os")
    if any(k in t for k in ["legal", "notice", "138", "arbitration", "odr", "write-off", "npa"]):
        prods.append("legal_odr")
    return prods


def analyze_message(message: str, lead: Lead, last_assistant_message: str = "") -> Dict[str, Any]:
    """
    Fast, zero-failure NLU extractor for intent, sentiment, entities, objections,
    opt-out signals, and contradictions against the lead's stored profile.
    """
    text = message.strip()
    t = text.lower()

    # 1. Opt-out detection (highest priority compliance check)
    opt_out = any(re.search(pat, t) for pat in OPT_OUT_PATTERNS)

    # 2. Discount extraction
    requested_discount = _extract_discount_pct(text)

    # 3. Competitor detection
    competitors = []
    for k, name in COMPETITOR_MAP.items():
        if re.search(rf"\b{re.escape(k)}\b", t) and name not in competitors:
            competitors.append(name)

    # 4. Volume & Buckets & Products
    new_accounts = _extract_accounts_count(text)
    new_buckets = _extract_buckets(text)
    new_products = _extract_products(text)

    # 5. Contradiction detection against existing lead profile
    contradictions: List[str] = []
    if new_accounts and lead.monthly_delinquent_accounts:
        prev = lead.monthly_delinquent_accounts
        ratio = max(new_accounts, prev) / max(min(new_accounts, prev), 1)
        if ratio >= 2.5:
            contradictions.append(
                f"Portfolio volume conflict: previously stated {prev:,} monthly accounts, now stated {new_accounts:,}."
            )
    if new_buckets and lead.target_buckets:
        if "only" in t and any(b not in lead.target_buckets for b in new_buckets):
            contradictions.append(
                f"DPD bucket conflict: previously noted '{lead.target_buckets}', now stated only '{', '.join(new_buckets)}'."
            )
    if ("no budget" in t or "zero budget" in t) and any(k in t for k in ["enterprise", "immediate", "asap", "this week"]):
        contradictions.append("Commercial conflict: requested immediate Enterprise rollout while stating zero budget.")

    # 6. Intent classification
    last_bot_lower = (last_assistant_message or "").lower()
    bot_just_offered_slot = any(
        p in last_bot_lower
        for p in [
            "shall i book",
            "lock in a",
            "book a 20-minute",
            "tomorrow at 11:00 am",
        ]
    )

    is_explicit_booking = bool(
        re.search(r"\b(book|schedule|reserve|confirm|lock|set\s*up|arrange)\b.*\b(demo|pilot|slot|meeting|session|it|now|call)\b", t)
        or re.search(r"\b(demo|pilot)\b.*\b(book|schedule|reserve|confirm|please|now|tomorrow|monday|tuesday|wednesday|thursday|friday)\b", t)
        or re.search(r"\b(want|need|like|let'?s\s+do|go\s+ahead\s+with|start)\s+(?:a\s+|the\s+|to\s+)?(live\s+)?(demo|pilot|30-day\s+pilot)\b", t)
        or re.fullmatch(r"(?:yes\s*,?\s*)?(?:please\s+)?(?:book(?:\s+it)?|book\s+demo|demo\s+please|start\s+pilot|book\s+pilot)[!.?,\s]*", t)
        or any(k in t for k in ["tomorrow at", "tuesday at", "wednesday at", "thursday at", "friday at", "monday at"])
    )
    is_affirmative = bool(
        re.fullmatch(r"(yes|yeah|yep|sure|ok|okay|sounds good|go ahead|please do|yes please|book it|do it|confirm)[!.?,\s]*", t)
    )

    is_booking_modification = bool(
        re.search(r"\b(reschedule|adjust|change|move|shift|postpone|update|modify|cancel)\b.*\b(time|slot|date|demo|pilot|meeting|booking|schedule|call)\b", t)
        or re.search(r"\b(time|slot|date|schedule)\b.*\b(reschedule|adjust|change|move|shift|update)\b", t)
        or re.search(r"\b(invite|add|include|bring)\b.*\b(colleague|colleagues|team|cto|vp|manager|email|people|member)\b", t)
        or (lead.stage == "converted" and any(k in t for k in ["adjust time", "change time", "new time", "different time", "reschedule", "invite", "colleague", "cancel booking", "cancel demo"]))
    )

    if opt_out:
        intent = "opt_out"
    elif re.search(r"\b(opt[\s-]?in|re-?subscribe|unblock|resume chat)\b", t):
        intent = "opt_in_resume"
    elif requested_discount is not None and requested_discount > 10.0:
        intent = "unauthorized_discount_request"
    elif is_booking_modification:
        intent = "booking_management"
    elif is_explicit_booking or (bot_just_offered_slot and is_affirmative):
        intent = "booking_conversion"
    elif re.fullmatch(r"(hi|hello|hey|good morning|good afternoon|good evening|namaste)[!.?,\s]*", t):
        intent = "greeting"
    elif is_affirmative or re.fullmatch(r"(tell me more|let'?s see)[!.?,\s]*", t):
        intent = "affirmative_followup"
    elif any(k in t for k in ["call me back", "callback", "next week", "later", "busy right now"]):
        intent = "callback_request"
    elif competitors:
        intent = "competitor_comparison"
    elif any(k in t for k in ["price", "pricing", "cost", "fee", "expensive", "budget", "roi", "quote", "discount"]):
        intent = "pricing_inquiry"
    elif any(k in t for k in ["rbi", "compliance", "iso", "soc", "security", "data", "harassment", "privacy", "localization"]):
        intent = "compliance_security_inquiry"
    elif any(k in t for k in ["integration", "integrate", "api", "sftp", "lms", "los", "deploy", "go live", "how long"]):
        intent = "integration_inquiry"
    elif any(k in t for k in ["not sure", "undecided", "thinking", "maybe", "confused", "exploring", "just looking", "need time"]):
        intent = "undecided_exploration"
    elif any(k in t for k in ["human", "speak to someone", "sales manager", "vp", "escalate"]):
        intent = "human_escalation"
    elif any(k in t for k in ["not interested", "no thanks", "already locked in", "won't work"]):
        intent = "objection_rejection"
    else:
        intent = "product_discovery"

    # 7. Sentiment scoring
    pos_words = ["great", "good", "interested", "love", "awesome", "yes", "sure", "confirm", "book", "pilot", "demo", "helpful", "sounds good", "impressive", "let's do"]
    neg_words = ["stop", "spam", "annoying", "expensive", "too high", "robotic", "bad", "hate", "no thanks", "not interested", "waste", "never", "terrible", "frustrated"]
    pos_hits = sum(1 for w in pos_words if w in t)
    neg_hits = sum(1 for w in neg_words if w in t)
    if opt_out:
        sentiment, sentiment_score = "negative", -0.85
    elif pos_hits > neg_hits:
        sentiment, sentiment_score = "positive", min(0.95, 0.35 + 0.2 * pos_hits)
    elif neg_hits > pos_hits:
        sentiment, sentiment_score = "negative", max(-0.9, -0.3 - 0.2 * neg_hits)
    else:
        sentiment, sentiment_score = "neutral", 0.05

    # 8. Objections extraction
    objections: List[str] = []
    if any(k in t for k in ["expensive", "costly", "budget", "too high", "cheaper"]):
        objections.append("pricing_budget")
    if any(k in t for k in ["robotic", "irritate", "borrower experience", "hindi", "hinglish"]):
        objections.append("voice_ai_quality")
    if any(k in t for k in ["integration", "it bandwidth", "lms", "los", "core banking", "time to deploy"]):
        objections.append("integration_effort")
    if any(k in t for k in ["in-house", "existing agency", "already have", "already using"]):
        objections.append("existing_vendor_incumbent")
    if any(k in t for k in ["rbi", "compliance", "audit", "security", "data"]):
        objections.append("compliance_security")
    if requested_discount is not None and requested_discount > 10.0:
        objections.append("unauthorized_discount_demand")

    # 9. Timeline extraction
    timeline = None
    if any(k in t for k in ["immediately", "asap", "this month", "next week", "urgent"]):
        timeline = "Immediate (< 30 days)"
    elif any(k in t for k in ["next quarter", "q2", "q3", "q4", "2-3 months", "few months"]):
        timeline = "1-3 months"
    elif any(k in t for k in ["next year", "6 months", "exploring"]):
        timeline = "3-6+ months"

    return {
        "intent": intent,
        "sentiment": sentiment,
        "sentiment_score": round(sentiment_score, 2),
        "opt_out": opt_out,
        "requested_discount_pct": requested_discount,
        "competitors": competitors,
        "new_accounts": new_accounts,
        "new_buckets": new_buckets,
        "new_products": new_products,
        "objections": objections,
        "contradictions": contradictions,
        "timeline": timeline,
        "is_complex_turn": intent in {
            "competitor_comparison",
            "unauthorized_discount_request",
            "compliance_security_inquiry",
            "human_escalation",
        } or bool(contradictions),
    }


def score_lead(lead: Lead, nlu: Dict[str, Any]) -> Tuple[int, float]:
    """
    Hybrid BANT Lead Qualification Score (0-100) + Logistic Conversion Probability (0.0-1.0).
    """
    if lead.opted_out or nlu.get("opt_out"):
        return 0, 0.0
    if lead.stage == "converted":
        return max(lead.qualification_score or 88, 90), max(lead.conversion_probability or 0.9, 0.94)

    score = 15  # baseline inbound lead

    # Segment & role authority fit (0-20)
    if (lead.segment or "").upper() in {"NBFC", "BANK", "FINTECH", "ARC"}:
        score += 12
    if lead.role and any(r in lead.role.lower() for r in ["head", "vp", "chief", "cro", "cto", "director", "founder", "manager"]):
        score += 8

    # Volume / Deal size fit (0-25)
    accts = lead.monthly_delinquent_accounts or 0
    if accts >= 100_000:
        score += 25
    elif accts >= 25_000:
        score += 20
    elif accts >= 5_000:
        score += 14
    elif accts > 0:
        score += 8

    # Need & product clarity (0-20)
    if lead.target_buckets:
        score += 10
    if lead.products_of_interest:
        score += 10

    # Timeline & engagement (0-20)
    if lead.timeline and "Immediate" in lead.timeline:
        score += 12
    elif lead.timeline:
        score += 6
    score += min(8, (lead.touch_count or 0) * 2)

    # Intent & sentiment adjustment (-15 to +15)
    intent = nlu.get("intent", "")
    if intent == "booking_conversion":
        score += 15
    elif intent in {"pricing_inquiry", "competitor_comparison", "compliance_security_inquiry"}:
        score += 8
    elif intent == "objection_rejection":
        score -= 15

    sent_score = float(nlu.get("sentiment_score", 0.0))
    score += int(sent_score * 8)

    score = max(5, min(98, score))

    # Logistic conversion probability calibrated to score
    logit = (score - 55.0) / 14.0
    prob = 1.0 / (1.0 + math.exp(-logit))
    return score, round(prob, 3)


def merge_json_list(existing_json: Optional[str], new_items: List[str]) -> Optional[str]:
    if not new_items:
        return existing_json
    try:
        curr = json.loads(existing_json) if existing_json else []
    except Exception:
        curr = []
    for item in new_items:
        if item not in curr:
            curr.append(item)
    return json.dumps(curr)
