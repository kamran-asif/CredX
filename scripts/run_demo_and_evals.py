"""
CLI runner for engineering & assignment evaluation:
Seeds the 7 mandatory edge-case scenarios, runs the 8-dimension AI evaluation benchmark,
and regenerates the Automated Daily Management Report — keeping test/chaos tooling out of the customer UI.

Usage:
    python -m scripts.run_demo_and_evals
"""

from backend.app.database import SessionLocal, init_db
from backend.app.services.demo_scenarios import seed_all_mandatory_scenarios
from backend.app.services.eval_service import run_evaluation_suite
from backend.app.services.reporting_service import generate_daily_management_report


def main() -> None:
    init_db()
    db = SessionLocal()
    try:
        print("1. Seeding all 7 mandatory assignment scenarios...")
        demo_res = seed_all_mandatory_scenarios(db)
        for o in demo_res["outcomes"]:
            print(f"   - {o['scenario_id']}: {o['lead_name']} -> stage={o['final_stage']}, disposition={o['final_disposition']}")

        print("\n2. Running 8-dimension AI Evaluation & Reliability Suite...")
        eval_res = run_evaluation_suite(db)
        print(f"   - Passed: {eval_res['passed_cases']}/{eval_res['total_cases']} ({eval_res['metrics']['overall_pass_rate_pct']}%)")
        print(f"   - Hallucination Rate: {eval_res['metrics']['hallucination_rate_pct']}%")
        print(f"   - Failure Recovery Rate: {eval_res['metrics']['failure_recovery_rate_pct']}%")

        print("\n3. Generating Automated Daily Management Report...")
        rep = generate_daily_management_report(db, deliver=True)
        print(f"   - Saved report #{rep['report_id']} ({rep['report_date']}) -> reports/sample_daily_management_report.md")
    finally:
        db.close()


if __name__ == "__main__":
    main()
