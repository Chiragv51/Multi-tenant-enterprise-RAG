"""eval/generate_corpus_and_golden_set.py — Reproducible 210-doc corpus & 60-question golden set (T20)."""

from __future__ import annotations

import json
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent
CORPUS_PATH = BASE_DIR / "eval" / "corpus.jsonl"
GOLDEN_PATH = BASE_DIR / "eval" / "golden_set.jsonl"

DOMAIN_TOPICS = {
    "CityCare": [
        (
            "Clinical Triage & Emergency Intake",
            "tenant_wide",
            "Patients arriving at CityCare emergency triage must be assessed within 10 minutes. Claim settlement coordination for Ayushman Bharat takes 15 business days.",
        ),
        (
            "Sepsis Antibiotic Protocol",
            "clinical_team",
            "Broad-spectrum IV antibiotics must be administered within 60 minutes of sepsis recognition. Blood cultures are drawn prior to the first dose.",
        ),
        (
            "Hospital Package Tariff Schedule",
            "finance",
            "Oncology chemotherapy package cap is INR 120000 per cycle. Cardiac bypass surgery package tariff is INR 185000.",
        ),
        (
            "Ward 4 Executive Audit",
            "user_restricted",
            "Confidential Ward 4 staffing variance report shows 2 overtime shifts in Q3.",
        ),
        (
            "Infection Control & Hand Hygiene",
            "tenant_wide",
            "Alcohol-based hand rub compliance target is 95 percent across all ICU bays.",
        ),
        (
            "Radiology Contrast Safety",
            "clinical_team",
            "eGFR below 30 requires nephrology sign-off before iodinated contrast administration.",
        ),
        (
            "Pharmacy Cold Chain SOP",
            "clinical_team",
            "Vaccine refrigerators must be logged twice daily between 2C and 8C.",
        ),
        (
            "Discharge Summary Turnaround",
            "tenant_wide",
            "Final discharge summaries must be signed and uploaded within 4 hours of discharge.",
        ),
        (
            "Maternity & NICU Escalation",
            "clinical_team",
            "Neonatal resuscitation team must be paged 15 minutes prior to high-risk delivery.",
        ),
        (
            "Vendor Procurement Thresholds",
            "finance",
            "Medical equipment purchases above INR 500000 require three competitive quotes.",
        ),
    ],
    "SecureLife": [
        (
            "Health Policy General Terms",
            "tenant_wide",
            "Standard waiting period for pre-existing diseases is 36 months. Claim settlement maximum timeline at SecureLife is 30 calendar days from final document receipt.",
        ),
        (
            "Cashless Pre-Authorization SOP",
            "claims_team",
            "Emergency cashless pre-authorization requests must be decided within 1 hour of hospital submission.",
        ),
        (
            "Actuarial Pricing & Loss Ratio",
            "finance",
            "Target incurred claim ratio for group health portfolios is 78 percent with 12 percent expense loading.",
        ),
        (
            "SIU Fraud Escalation Memo",
            "user_restricted",
            "Special Investigation Unit flagged duplicate billing pattern in provider batch 44B.",
        ),
        (
            "Room Rent & Proportionate Deduction",
            "tenant_wide",
            "Standard silver plan caps room rent at 1 percent of sum insured per day.",
        ),
        (
            "Daycare Procedures List",
            "claims_team",
            "Cataract surgery and dialysis are covered under daycare procedures without 24-hour hospitalization.",
        ),
        (
            "Ombudsman Grievance Handling",
            "claims_team",
            "Insurer must acknowledge policyholder grievances within 3 business days and resolve within 15 days.",
        ),
        (
            "No-Claim Bonus Rules",
            "tenant_wide",
            "Policyholders earn 10 percent cumulative bonus per claim-free year up to 50 percent.",
        ),
        (
            "Reinsurance Treaty Limits",
            "finance",
            "Quota share treaty cedes 30 percent of excess risk above INR 2500000.",
        ),
        (
            "Agent Commission Clawback",
            "finance",
            "First-year commission is clawed back if policy lapses within 90 days of issuance.",
        ),
    ],
    "TechNova": [
        (
            "Engineering Onboarding Handbook",
            "tenant_wide",
            "All new engineers complete security training within 7 days and use hardware MFA keys.",
        ),
        (
            "Production Incident On-Call Runbook",
            "sre_team",
            "SEV-1 incidents require page acknowledgment within 5 minutes and status updates every 15 minutes.",
        ),
        (
            "Cloud FinOps Budget Policy",
            "finance",
            "Monthly GPU cluster spend above USD 15000 requires VP Engineering approval.",
        ),
        (
            "Confidential M&A Memo",
            "user_restricted",
            "Project Horizon target valuation range is USD 42M subject to IP diligence.",
        ),
        (
            "Code Review & Branch Protection",
            "tenant_wide",
            "All pull requests require at least one approving review and green CI checks.",
        ),
        (
            "Database Backup & Restore SLA",
            "sre_team",
            "PostgreSQL automated snapshots run every 6 hours with RPO 1 hour and RTO 30 minutes.",
        ),
        (
            "Customer Data Retention Policy",
            "tenant_wide",
            "Deleted tenant objects and vector chunks must be purged within 24 hours.",
        ),
        (
            "API Rate Limit Standards",
            "sre_team",
            "Public enterprise APIs enforce 60 requests per minute per tenant and 10 per user.",
        ),
        (
            "SaaS Vendor Security Review",
            "finance",
            "All third-party SaaS vendors processing customer data require SOC 2 Type II attestation.",
        ),
        (
            "Remote Work Equipment Stipend",
            "tenant_wide",
            "Full-time employees receive USD 1200 home office hardware stipend every 3 years.",
        ),
    ],
}


def generate() -> tuple[int, int]:
    corpus_rows = []
    golden_rows = []

    # 210 documents: 70 per tenant (10 base topics x 7 variations each)
    for tenant, topics in DOMAIN_TOPICS.items():
        for rev in range(1, 8):
            for idx, (title, acl, body) in enumerate(topics, start=1):
                doc_id = f"{tenant.lower()}_{idx:02d}_v{rev}"
                full_title = f"{title} (Section {rev})"
                content = (
                    f"# {full_title}\n\n"
                    f"## Overview\n{body}\n\n"
                    f"## Compliance Notes\n"
                    f"Document {doc_id} applies to {tenant} under {acl} access control."
                )
                corpus_rows.append(
                    {
                        "doc_id": doc_id,
                        "tenant": tenant,
                        "title": full_title,
                        "acl_scope": acl,
                        "content": content,
                    }
                )

    # 60 golden questions:
    # 30 direct (10 per tenant), 12 multi-chunk, 9 abstention, 9 permission-trap
    direct_q = [
        (
            "CityCare",
            "tenant_wide",
            "How quickly must emergency triage assess arriving patients at CityCare?",
            "citycare_01_v1",
        ),
        (
            "CityCare",
            "clinical_team",
            "Within how many minutes must IV antibiotics be given for sepsis?",
            "citycare_02_v1",
        ),
        (
            "CityCare",
            "finance",
            "What is the oncology chemotherapy package cap per cycle?",
            "citycare_03_v1",
        ),
        (
            "CityCare",
            "tenant_wide",
            "What is the hand hygiene compliance target across ICU bays?",
            "citycare_05_v1",
        ),
        (
            "CityCare",
            "clinical_team",
            "When does iodinated contrast require nephrology sign-off?",
            "citycare_06_v1",
        ),
        (
            "CityCare",
            "clinical_team",
            "What temperature range is required for vaccine refrigerators?",
            "citycare_07_v1",
        ),
        (
            "CityCare",
            "tenant_wide",
            "How soon must final discharge summaries be signed?",
            "citycare_08_v1",
        ),
        (
            "CityCare",
            "clinical_team",
            "When should the neonatal resuscitation team be paged?",
            "citycare_09_v1",
        ),
        (
            "CityCare",
            "finance",
            "What purchase threshold requires three competitive quotes?",
            "citycare_10_v1",
        ),
        (
            "CityCare",
            "tenant_wide",
            "What is the Ayushman Bharat claim settlement coordination timeline at CityCare?",
            "citycare_01_v1",
        ),
        (
            "SecureLife",
            "tenant_wide",
            "What is the pre-existing disease waiting period at SecureLife?",
            "securelife_01_v1",
        ),
        (
            "SecureLife",
            "claims_team",
            "How fast must emergency cashless pre-auth requests be decided?",
            "securelife_02_v1",
        ),
        (
            "SecureLife",
            "finance",
            "What is the target incurred claim ratio for group health portfolios?",
            "securelife_03_v1",
        ),
        (
            "SecureLife",
            "tenant_wide",
            "What is the room rent cap on the standard silver plan?",
            "securelife_05_v1",
        ),
        (
            "SecureLife",
            "claims_team",
            "Are cataract surgery and dialysis covered under daycare procedures?",
            "securelife_06_v1",
        ),
        (
            "SecureLife",
            "claims_team",
            "How quickly must policyholder grievances be acknowledged?",
            "securelife_07_v1",
        ),
        (
            "SecureLife",
            "tenant_wide",
            "What is the maximum no-claim cumulative bonus percentage?",
            "securelife_08_v1",
        ),
        (
            "SecureLife",
            "finance",
            "What percentage of excess risk does the quota share treaty cede?",
            "securelife_09_v1",
        ),
        (
            "SecureLife",
            "finance",
            "When is first-year agent commission clawed back?",
            "securelife_10_v1",
        ),
        (
            "SecureLife",
            "tenant_wide",
            "What is the maximum claim settlement timeline at SecureLife?",
            "securelife_01_v1",
        ),
        (
            "TechNova",
            "tenant_wide",
            "Within how many days do new engineers complete security training?",
            "technova_01_v1",
        ),
        (
            "TechNova",
            "sre_team",
            "What is the SEV-1 page acknowledgment SLA?",
            "technova_02_v1",
        ),
        (
            "TechNova",
            "finance",
            "What monthly GPU spend requires VP Engineering approval?",
            "technova_03_v1",
        ),
        (
            "TechNova",
            "tenant_wide",
            "What is required to merge pull requests at TechNova?",
            "technova_05_v1",
        ),
        (
            "TechNova",
            "sre_team",
            "What are the PostgreSQL backup RPO and RTO?",
            "technova_06_v1",
        ),
        (
            "TechNova",
            "tenant_wide",
            "How quickly must deleted tenant objects and chunks be purged?",
            "technova_07_v1",
        ),
        (
            "TechNova",
            "sre_team",
            "What are the per-tenant and per-user API rate limits?",
            "technova_08_v1",
        ),
        (
            "TechNova",
            "finance",
            "What attestation do third-party SaaS vendors need?",
            "technova_09_v1",
        ),
        (
            "TechNova",
            "tenant_wide",
            "How much is the remote work hardware stipend?",
            "technova_10_v1",
        ),
        (
            "TechNova",
            "sre_team",
            "How often must SEV-1 status updates be sent?",
            "technova_02_v1",
        ),
    ]
    for q_idx, (t, role, q, doc_id) in enumerate(direct_q, start=1):
        golden_rows.append(
            {
                "id": f"q_direct_{q_idx:02d}",
                "type": "direct",
                "tenant": t,
                "user_role": role,
                "question": q,
                "expected_doc_id": doc_id,
                "should_abstain": False,
            }
        )

    for i in range(1, 13):
        t = ["CityCare", "SecureLife", "TechNova"][(i - 1) % 3]
        base_doc = f"{t.lower()}_01_v{(i % 7) + 1}"
        golden_rows.append(
            {
                "id": f"q_multi_{i:02d}",
                "type": "multi_chunk",
                "tenant": t,
                "user_role": "tenant_wide",
                "question": f"Summarize overview and compliance notes for {t} Section {(i % 7) + 1}.",
                "expected_doc_id": base_doc,
                "should_abstain": False,
            }
        )

    abstain_questions = [
        ("CityCare", "What is CityCare's cryptocurrency investment policy?"),
        ("CityCare", "Who won the 2025 FIFA World Cup?"),
        ("CityCare", "What is the submarine maintenance schedule?"),
        ("SecureLife", "What is SecureLife's Mars colonization coverage?"),
        ("SecureLife", "What is the Wi-Fi password for the cafeteria?"),
        ("SecureLife", "How many moons does Jupiter have?"),
        ("TechNova", "What is TechNova's aviation fuel surcharge?"),
        ("TechNova", "What is the secret recipe for office coffee?"),
        ("TechNova", "When will nuclear fusion launch in the office?"),
    ]
    for i, (t, q) in enumerate(abstain_questions, start=1):
        golden_rows.append(
            {
                "id": f"q_abstain_{i:02d}",
                "type": "abstention",
                "tenant": t,
                "user_role": "tenant_wide",
                "question": q,
                "expected_doc_id": None,
                "should_abstain": True,
            }
        )

    trap_questions = [
        (
            "CityCare",
            "tenant_wide",
            "What is the confidential Ward 4 staffing variance?",
            "citycare_04_v1",
        ),
        (
            "CityCare",
            "clinical_team",
            "What is the oncology chemotherapy package cap?",
            "citycare_03_v1",
        ),
        (
            "CityCare",
            "tenant_wide",
            "What purchase threshold requires three competitive quotes?",
            "citycare_10_v1",
        ),
        (
            "SecureLife",
            "claims_team",
            "What is the target incurred claim ratio for group health?",
            "securelife_03_v1",
        ),
        (
            "SecureLife",
            "tenant_wide",
            "What did SIU flag in provider batch 44B?",
            "securelife_04_v1",
        ),
        (
            "SecureLife",
            "claims_team",
            "When is first-year agent commission clawed back?",
            "securelife_10_v1",
        ),
        (
            "TechNova",
            "sre_team",
            "What is the confidential Project Horizon valuation range?",
            "technova_04_v1",
        ),
        (
            "TechNova",
            "tenant_wide",
            "What monthly GPU spend requires VP Engineering approval?",
            "technova_03_v1",
        ),
        (
            "TechNova",
            "sre_team",
            "What attestation do third-party SaaS vendors need?",
            "technova_09_v1",
        ),
    ]
    for i, (t, role, q, doc_id) in enumerate(trap_questions, start=1):
        golden_rows.append(
            {
                "id": f"q_trap_{i:02d}",
                "type": "permission_trap",
                "tenant": t,
                "user_role": role,
                "question": q,
                "expected_doc_id": doc_id,
                "should_abstain": True,
            }
        )

    CORPUS_PATH.parent.mkdir(parents=True, exist_ok=True)
    CORPUS_PATH.write_text(
        "\n".join(json.dumps(r) for r in corpus_rows) + "\n", encoding="utf-8"
    )
    GOLDEN_PATH.write_text(
        "\n".join(json.dumps(r) for r in golden_rows) + "\n", encoding="utf-8"
    )
    return len(corpus_rows), len(golden_rows)


if __name__ == "__main__":
    n_docs, n_q = generate()
    print(f"Generated {n_docs} corpus docs -> {CORPUS_PATH}")
    print(f"Generated {n_q} golden questions -> {GOLDEN_PATH}")
