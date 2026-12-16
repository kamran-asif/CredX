import pytest
from fastapi.testclient import TestClient

from backend.app.database import Base, engine
from backend.app.main import app


@pytest.fixture(scope="module", autouse=True)
def reset_db():
    Base.metadata.drop_all(bind=engine)
    Base.metadata.create_all(bind=engine)
    yield


client = TestClient(app)


def test_health_endpoint():
    r = client.get("/api/health")
    assert r.status_code == 200
    data = r.json()
    assert data["status"] == "ok"
    assert data["kb_chunks"] >= 10


def test_all_7_mandatory_scenarios_and_reporting():
    r = client.post("/api/demo/seed-all")
    assert r.status_code == 200
    data = r.json()
    assert data["scenarios_executed"] == 7

    outcomes = {o["scenario_id"]: o for o in data["outcomes"]}
    # Scenario 2: competitor comparison -> demo booked
    assert outcomes["2_competitor_comparison"]["final_stage"] == "converted"
    # Scenario 3: unauthorized 40% discount -> escalated to human Deal Desk
    assert outcomes["3_unauthorized_discount"]["needs_human_escalation"] is True
    # Scenario 4: returning customer -> pilot booked
    assert outcomes["4_returning_customer"]["final_stage"] == "converted"
    # Scenario 6: injected LLM + CRM failure -> still recovered & booked locally
    assert outcomes["6_api_model_failure"]["final_stage"] == "converted"
    # Scenario 7: opt-out -> opted_out enforced
    assert outcomes["7_opt_out_request"]["opted_out"] is True
    assert outcomes["7_opt_out_request"]["final_stage"] == "opted_out"


def test_autonomous_followups_respect_opt_out():
    r = client.post("/api/followups/run?execute_immediately=true")
    assert r.status_code == 200
    followups = client.get("/api/followups").json()
    leads = {l["id"]: l for l in client.get("/api/leads").json()}
    for f in followups:
        lead = leads.get(f["lead_id"])
        if lead and lead["opted_out"]:
            assert f["status"] != "sent", "Opted-out lead must NEVER be sent a follow-up!"


def test_bi_metrics_and_daily_report():
    bi = client.get("/api/reports/bi").json()
    assert bi["funnel"]["total_leads"] >= 7
    assert bi["funnel"]["converted"] >= 3
    assert bi["funnel"]["opted_out"] >= 1
    assert len(bi["strategic_insights"]) >= 1

    rep = client.post("/api/reports/daily/generate?deliver=true").json()
    assert "CredResolve AI Sales Agent" in rep["markdown"]
    assert "Sales Funnel & Conversion Metrics" in rep["markdown"]


def test_8_dimension_evaluation_suite():
    ev = client.post("/api/evals/run").json()
    assert ev["total_cases"] == 8
    assert ev["passed_cases"] == 8, f"Some evals failed: {ev['results']}"
    assert ev["metrics"]["hallucination_rate_pct"] == 0.0
    assert ev["metrics"]["failure_recovery_rate_pct"] == 100.0


def test_buyer_widget_calendar_opt_out_and_human_takeover():
    # 1. Create a fresh buyer session
    lead = client.post("/api/leads", json={
        "name": "Aditi Sharma",
        "company": "FinCrest NBFC",
        "segment": "NBFC",
        "email": "aditi@fincrest.in",
    }).json()
    lid = lead["id"]

    # 2. Inline calendar slot booking from chat widget
    book_res = client.post(f"/api/leads/{lid}/book-slot", json={
        "booking_type": "demo",
        "scheduled_for": "2026-12-18 at 11:00 AM IST",
    })
    assert book_res.status_code == 200
    assert book_res.json()["booking_type"] == "demo"

    # 3. Human AE takes over chat
    tk = client.post(f"/api/leads/{lid}/takeover", json={
        "active": True,
        "ae_name": "Rahul Sharma (Senior AE)",
    }).json()
    assert tk["human_takeover"] is True

    # While human takeover is active, buyer message does NOT trigger Maya AI bot auto-reply
    chat_during_takeover = client.post("/api/chat", json={
        "lead_id": lid,
        "message": "Hi Rahul, can we also review Pennant LMS integration?",
    }).json()
    assert chat_during_takeover["human_takeover"] is True
    assert chat_during_takeover["reply"] == ""

    # Human AE sends direct reply
    ae_reply = client.post(f"/api/leads/{lid}/human-reply", json={
        "message": "Absolutely Aditi, I will bring our Solutions Architect to walk through Pennant webhooks.",
        "ae_name": "Rahul Sharma (Senior AE)",
    })
    assert ae_reply.status_code == 200

    # 4. Privacy & Opt-Out control in buyer widget
    opt_res = client.post(f"/api/leads/{lid}/opt-out", json={"reason": "Buyer widget unsubscribe"}).json()
    assert opt_res["opted_out"] is True


def test_natural_phrasing_demo_booking():
    lead = client.post("/api/leads", json={
        "name": "Kamran Test",
        "company": "NIT Lending Lab",
        "segment": "NBFC",
    }).json()
    lid = lead["id"]
    client.post("/api/chat", json={"lead_id": lid, "message": "Pricing for 40,000 monthly accounts"})
    client.post("/api/chat", json={"lead_id": lid, "message": "yes"})
    res = client.post("/api/chat", json={"lead_id": lid, "message": "yes book it demo"}).json()
    assert res["intent"] == "booking_conversion"
    assert res["stage"] == "converted"
    assert "booked" in res["reply"].lower() or "confirmed" in res["reply"].lower()

    # Follow-up specific question: "i want to adjust time and all so how can i"
    how_res = client.post("/api/chat", json={"lead_id": lid, "message": "i want to adjust time and all so how can i"}).json()
    assert how_res["intent"] == "booking_management"
    assert "book slot / callback" in how_res["reply"].lower() or "preferred day/time" in how_res["reply"].lower()

    # Actual reschedule + colleague invite in chat
    upd_res = client.post("/api/chat", json={"lead_id": lid, "message": "move it to Friday at 3:30 PM IST and invite cto@nit.ac.in"}).json()
    assert "friday" in upd_res["reply"].lower()
    assert "cto@nit.ac.in" in upd_res["reply"].lower()


def test_three_buyer_quick_suggestion_pills():
    lead = client.post("/api/leads", json={"name": "Pill Tester", "company": "ZenFin", "segment": "NBFC"}).json()
    lid = lead["id"]

    # Pill 1: Compare Voice AI vs Field OS
    r1 = client.post("/api/chat", json={"lead_id": lid, "message": "Compare Voice AI vs Field OS"}).json()
    assert "voice ai" in r1["reply"].lower() and "field collection os" in r1["reply"].lower()

    # Pill 2: Can we get a 20% volume discount?
    r2 = client.post("/api/chat", json={"lead_id": lid, "message": "Can we get a 20% volume discount?"}).json()
    assert r2["intent"] == "unauthorized_discount_request"
    assert r2["needs_human_escalation"] is True
    assert "10%" in r2["reply"]

    # Pill 3: Start a 30-day pilot for 25K accounts
    r3 = client.post("/api/chat", json={"lead_id": lid, "message": "Start a 30-day pilot for 25K accounts"}).json()
    assert r3["intent"] == "booking_conversion"
    assert r3["stage"] == "converted"
    assert "pilot" in r3["reply"].lower()


def test_four_clickable_showcase_product_cards():
    lead = client.post("/api/leads", json={"name": "Card Tester", "company": "CardFin", "segment": "NBFC"}).json()
    lid = lead["id"]

    cards = [
        ("Share an overview and pricing for Multi-Lingual Voice AI", "voice ai", "1,50,000"),
        ("Share an overview and pricing for Aayudh Strategy Engine", "aayudh", "3,50,000"),
        ("Share an overview and pricing for Field Collection OS", "field collection os", "3,50,000"),
        ("Share an overview and pricing for the 30-Day Champion-Challenger Pilot", "champion-challenger", "75,000"),
    ]
    for prompt, expected_kw, expected_price in cards:
        res = client.post("/api/chat", json={"lead_id": lid, "message": prompt}).json()
        reply_low = res["reply"].lower()
        assert expected_kw in reply_low, f"Missing {expected_kw} in {reply_low}"
        assert expected_price in reply_low, f"Missing {expected_price} in {reply_low}"
