"""Unit tests for M4 JobScout deterministic extraction, eligibility, and verification."""

from datetime import datetime, timedelta, timezone

import httpx

from applications.jobscout.extraction.normalizer import (
    canonicalize_url,
    extract_jsonld_job_postings,
    extract_skills_from_text,
    normalize_raw_item,
)
from applications.jobscout.matching.engine import EligibilityEngine
from applications.jobscout.models import (
    EligibilityStatus,
    RawDiscoveredItem,
    SourceType,
    VerificationStatus,
)
from applications.jobscout.profile.seed import default_mmmut_2027_profile
from applications.jobscout.verification.verifier import OpportunityVerifier


def test_url_canonicalization_strips_tracking_params() -> None:
    url = "https://boards.greenhouse.io/acme/jobs/123/?utm_source=linkedin&gh_src=abc&role=backend"
    assert canonicalize_url(url) == "https://boards.greenhouse.io/acme/jobs/123?role=backend"


def test_jsonld_and_skill_extraction() -> None:
    html = """
    <html><head>
    <script type="application/ld+json">
    {"@type": "JobPosting", "title": "Graduate Python Engineer",
     "hiringOrganization": {"name": "Acme AI"}, "validThrough": "2027-06-01"}
    </script></head>
    <body><p>Requirements: Python, FastAPI, PostgreSQL. Preferred: Kubernetes.</p></body></html>
    """
    postings = extract_jsonld_job_postings(html)
    assert len(postings) == 1
    assert postings[0]["title"] == "Graduate Python Engineer"

    req, pref = extract_skills_from_text(
        "Requirements: Python, FastAPI, PostgreSQL. Preferred: Kubernetes."
    )
    assert "Python" in req and "FastAPI" in req and "PostgreSQL" in req
    assert "Kubernetes" in pref


def test_eligibility_rules_distinguish_required_vs_preferred_and_experience() -> None:
    profile = default_mmmut_2027_profile()
    engine = EligibilityEngine()

    good_job = normalize_raw_item(
        RawDiscoveredItem(
            source_name="greenhouse:acme",
            source_type=SourceType.JOB_BOARD,
            source_url="https://acme.example/jobs/1",
            company="Acme",
            title="Graduate Software Engineer (Python / FastAPI)",
            raw_text=(
                "2027 B.Tech CSE graduates. Freshers welcome. "
                "Required: Python, FastAPI, PostgreSQL, Docker. "
                "Preferred: Kubernetes, Rust."
            ),
        ),
        candidate_skills=profile.skills,
    )
    res_good = engine.assess(profile, good_job)
    assert res_good.eligibility_status == EligibilityStatus.ELIGIBLE
    assert res_good.match_score >= 70.0

    senior_job = normalize_raw_item(
        RawDiscoveredItem(
            source_name="greenhouse:acme",
            source_type=SourceType.JOB_BOARD,
            source_url="https://acme.example/jobs/2",
            company="Acme",
            title="Senior Backend Engineer",
            raw_text="Requires 5+ years of experience in Python and PostgreSQL.",
        ),
        candidate_skills=profile.skills,
    )
    res_senior = engine.assess(profile, senior_job)
    assert res_senior.eligibility_status == EligibilityStatus.INELIGIBLE

    lead_title_only = normalize_raw_item(
        RawDiscoveredItem(
            source_name="remoteok",
            source_type=SourceType.JOB_BOARD,
            source_url="https://acme.example/jobs/3",
            company="Acme",
            title="Senior Python Engineer",
            raw_text="Build APIs in Python and FastAPI.",
        ),
        candidate_skills=profile.skills,
    )
    res_lead = engine.assess(profile, lead_title_only)
    assert res_lead.eligibility_status == EligibilityStatus.INELIGIBLE


async def test_independent_verifier_handles_open_closed_and_expired() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if "open" in str(request.url):
            return httpx.Response(200, text="<html><body>Apply now!</body></html>")
        if "filled" in str(request.url):
            return httpx.Response(200, text="<html><body>No longer accepting applications.</body></html>")
        return httpx.Response(404, text="Not Found")

    verifier = OpportunityVerifier()
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        r_open = await verifier.verify("https://jobs.example/open", client=client)
        assert r_open.status == VerificationStatus.VERIFIED_OPEN

        r_filled = await verifier.verify("https://jobs.example/filled", client=client)
        assert r_filled.status == VerificationStatus.CLOSED

        r_404 = await verifier.verify("https://jobs.example/missing", client=client)
        assert r_404.status == VerificationStatus.CLOSED

        r_exp = await verifier.verify(
            "https://jobs.example/open",
            deadline_at=datetime.now(timezone.utc) - timedelta(days=1),
            client=client,
        )
        assert r_exp.status == VerificationStatus.EXPIRED
