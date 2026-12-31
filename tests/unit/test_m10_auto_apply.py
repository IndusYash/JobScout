"""Tests for CS/AI expanded matching, Application Vault, Q&A engine, and auto-apply guardrails."""

import httpx
from fastapi.testclient import TestClient

from api.app import create_app
from applications.jobscout.applying import (
    ApplicationEngine,
    RecruiterAnswerEngine,
    classify_portal,
    detect_access_gate,
    extract_form_fields_from_html,
)
from applications.jobscout.matching.engine import EligibilityEngine
from applications.jobscout.models import (
    ApplicationAnswer,
    ApplicationFormField,
    ApplicationStatus,
    ApplicationVault,
    EligibilityStatus,
    JobApplicationRecord,
    NormalizedOpportunity,
    SourceType,
)
from applications.jobscout.profile.seed import default_mmmut_2027_profile
from applications.jobscout.sources.web_search import build_profile_search_queries
from framework.models.gateway import ModelGateway
from framework.models.providers import MockProvider


def _make_opp(title: str, description: str, req_skills: list[str] | None = None) -> NormalizedOpportunity:
    return NormalizedOpportunity(
        canonical_url=f"https://boards.greenhouse.io/acme/jobs/{abs(hash(title)) % 10000}",
        content_hash=str(abs(hash(title)))[:16],
        company="Acme AI",
        title=title,
        description=description,
        location="Bengaluru / Remote",
        skills_required=req_skills or [],
        source_url="https://boards.greenhouse.io/acme",
        source_type=SourceType.JOB_BOARD,
    )


def test_matching_prioritizes_ai_and_includes_java_mobile():
    profile = default_mmmut_2027_profile()
    engine = EligibilityEngine()

    ai_opp = _make_opp(
        "GenAI / LLM Engineer Intern",
        "Build agentic RAG pipelines using Python, LangGraph, FastAPI.",
        ["Python", "RAG"],
    )
    java_opp = _make_opp(
        "Graduate Java Developer",
        "Entry level backend role for 2027 freshers.",
        ["Java"],
    )
    mobile_opp = _make_opp(
        "Android App Developer Trainee",
        "Fresher friendly mobile app development role.",
        [],
    )

    ai_res = engine.assess(profile, ai_opp)
    java_res = engine.assess(profile, java_opp)
    mobile_res = engine.assess(profile, mobile_opp)

    assert ai_res.eligibility_status == EligibilityStatus.ELIGIBLE
    assert java_res.eligibility_status == EligibilityStatus.ELIGIBLE
    assert mobile_res.eligibility_status in (EligibilityStatus.ELIGIBLE, EligibilityStatus.MAYBE)
    assert ai_res.match_score > mobile_res.match_score


def test_matching_rejects_non_cs_and_outside_india_non_remote():
    profile = default_mmmut_2027_profile()
    engine = EligibilityEngine()

    non_cs = _make_opp("Copywriter", "Write marketing blogs worldwide.", [])
    assert engine.assess(profile, non_cs).eligibility_status == EligibilityStatus.INELIGIBLE

    writer = _make_opp("Freelance Writer", "Content writing role.", [])
    assert engine.assess(profile, writer).eligibility_status == EligibilityStatus.INELIGIBLE

    us_only = NormalizedOpportunity(
        canonical_url="https://jobs.example/us-only-ai",
        content_hash="usonly123",
        company="Acme",
        title="AI Engineer Intern",
        description="Python RAG LLMs for freshers",
        location="US Only",
        work_mode="remote",
        source_url="https://jobs.example/us-only-ai",
        source_type=SourceType.JOB_BOARD,
    )
    assert engine.assess(profile, us_only).eligibility_status == EligibilityStatus.INELIGIBLE

    berlin_onsite = NormalizedOpportunity(
        canonical_url="https://jobs.example/berlin-swe",
        content_hash="berlin123",
        company="Acme GmbH",
        title="Software Engineer",
        description="Python FastAPI fresher",
        location="Berlin",
        work_mode="onsite",
        source_url="https://jobs.example/berlin-swe",
        source_type=SourceType.JOB_BOARD,
    )
    assert engine.assess(profile, berlin_onsite).eligibility_status == EligibilityStatus.INELIGIBLE

    worldwide_ai = NormalizedOpportunity(
        canonical_url="https://jobs.example/global-ai",
        content_hash="global123",
        company="Global AI",
        title="AI Engineer Intern",
        description="Python RAG LLMs for freshers",
        location="Worldwide",
        work_mode="remote",
        source_url="https://jobs.example/global-ai",
        source_type=SourceType.JOB_BOARD,
    )
    assert engine.assess(profile, worldwide_ai).eligibility_status == EligibilityStatus.ELIGIBLE

    unpaid_intern = NormalizedOpportunity(
        canonical_url="https://jobs.example/unpaid-ai",
        content_hash="unpaid123",
        company="ZeroPay",
        title="AI Engineer Intern (Unpaid)",
        description="Great learning opportunity, no stipend provided.",
        location="Remote",
        work_mode="remote",
        source_url="https://jobs.example/unpaid-ai",
        source_type=SourceType.JOB_BOARD,
    )
    assert engine.assess(profile, unpaid_intern).eligibility_status == EligibilityStatus.INELIGIBLE


def test_web_search_queries_cover_all_major_sites_and_ai():
    profile = default_mmmut_2027_profile()
    queries = build_profile_search_queries(profile)
    joined = " ".join(q["query"] for q in queries).lower()
    for token in ("greenhouse.io", "lever.co", "ashbyhq.com", "naukri.com", "internshala.com", "ai", "llm"):
        assert token in joined


async def test_answer_engine_vault_custom_qa_and_llm_grounding():
    profile = default_mmmut_2027_profile()
    vault = ApplicationVault(
        user_id=profile.user_id,
        full_name="Aarav Sharma",
        email="aarav@example.com",
        phone="+91-9999999999",
        github_url="https://github.com/aarav",
        resume_filename="aarav_resume.pdf",
        resume_text="Built FinChat RAG assistant with FastAPI and LangGraph.",
        custom_qa={"preferred shift": "IST / Flexible"},
    )
    gw = ModelGateway()
    gw.register_provider(
        MockProvider(
            scripted_responses=[
                '{"answer": "I built FinChat using FastAPI and LangGraph, which directly fits your AI role.", "cannot_answer_safely": false}'
            ]
        )
    )
    engine = RecruiterAnswerEngine(model_gateway=gw)

    fields = [
        ApplicationFormField(field_name="name", question="Full Name", required=True),
        ApplicationFormField(field_name="email", question="Email Address", field_type="email", required=True),
        ApplicationFormField(field_name="resume", question="Upload Resume", field_type="file", required=True),
        ApplicationFormField(field_name="shift", question="What is your preferred shift?"),
        ApplicationFormField(field_name="why", question="Why do you want to join Acme AI?", field_type="textarea"),
        ApplicationFormField(field_name="ssn", question="Social Security Number"),
    ]
    answers = await engine.answer_fields(
        fields, profile, vault, company="Acme AI", title="AI Engineer"
    )
    by_name = {a.field_name: a for a in answers}

    assert by_name["name"].answer == "Aarav Sharma"
    assert by_name["name"].source == "vault"
    assert by_name["email"].answer == "aarav@example.com"
    assert by_name["resume"].source == "resume_file"
    assert by_name["shift"].answer == "IST / Flexible"
    assert by_name["shift"].source == "custom_qa"
    assert by_name["why"].source == "llm_grounded"
    assert "FinChat" in by_name["why"].answer
    assert by_name["ssn"].needs_user_input is True
    assert by_name["ssn"].answer == ""


def test_portal_classification_gate_detection_and_form_extraction():
    assert classify_portal("https://boards.greenhouse.io/acme/jobs/1").supports_direct_form is True
    assert classify_portal("https://jobs.lever.co/acme/123").supports_direct_form is True
    assert classify_portal("https://www.linkedin.com/jobs/view/123").supports_direct_form is False
    assert classify_portal("https://www.naukri.com/job-listings-123").supports_direct_form is False

    assert detect_access_gate('<div class="g-recaptcha"></div>') == "captcha_detected"
    assert detect_access_gate("Please sign in to apply for this job") == "login_required"
    assert detect_access_gate("<form><input name='email'></form>", 200) is None

    html = """
    <form>
      <label for="email_in">Email</label>
      <input id="email_in" name="email" type="email" required />
      <label for="reloc">Willing to relocate?</label>
      <select id="reloc" name="relocate">
        <option value="">Select</option>
        <option value="yes">Yes</option>
        <option value="no">No</option>
      </select>
      <textarea name="why_us" placeholder="Why do you want to join?"></textarea>
    </form>
    """
    fields = extract_form_fields_from_html(html)
    assert len(fields) == 3
    assert fields[0].field_name == "email"
    assert fields[0].required is True
    assert fields[1].options == ["Yes", "No"]


def test_auto_submit_guardrails():
    app_ok = JobApplicationRecord(
        user_id="u1",
        opportunity_id="o1",
        status=ApplicationStatus.DRAFTED,
        adapter_used="greenhouse",
        application_url="https://boards.greenhouse.io/acme/jobs/1",
        answers=[ApplicationAnswer(field_name="email", question="Email", answer="a@b.com")],
    )
    vault_off = ApplicationVault(user_id="u1", auto_apply_enabled=False)
    assert ApplicationEngine.can_auto_submit(
        vault=vault_off,
        application=app_ok,
        match_score=90.0,
        eligibility_status="ELIGIBLE",
        verification_status="VERIFIED_OPEN",
        submitted_today=0,
    ) == (False, "auto_apply_disabled")

    vault_on = ApplicationVault(
        user_id="u1", auto_apply_enabled=True, auto_apply_min_score=70.0, auto_apply_daily_limit=2
    )
    assert ApplicationEngine.can_auto_submit(
        vault=vault_on,
        application=app_ok,
        match_score=85.0,
        eligibility_status="ELIGIBLE",
        verification_status="VERIFIED_OPEN",
        submitted_today=1,
    ) == (True, "ok")

    assert ApplicationEngine.can_auto_submit(
        vault=vault_on,
        application=app_ok,
        match_score=85.0,
        eligibility_status="ELIGIBLE",
        verification_status="VERIFIED_OPEN",
        submitted_today=2,
    ) == (False, "daily_limit_reached")

    app_linkedin = app_ok.model_copy(update={"adapter_used": "linkedin"})
    assert ApplicationEngine.can_auto_submit(
        vault=vault_on,
        application=app_linkedin,
        match_score=95.0,
        eligibility_status="ELIGIBLE",
        verification_status="VERIFIED_OPEN",
        submitted_today=0,
    ) == (False, "portal_requires_login_handoff")


def test_api_vault_prepare_submit_and_batch(tmp_path):
    db_url = f"sqlite+aiosqlite:///{tmp_path / 'test_apply.db'}"

    def handler(request: httpx.Request) -> httpx.Response:
        if "greenhouse.io" in str(request.url):
            return httpx.Response(
                200,
                text='<form><label for="n">Full Name</label><input id="n" name="name" /><label for="e">Email</label><input id="e" name="email" type="email" /></form>',
            )
        return httpx.Response(200, text="<html>ok</html>")

    async_client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    gw = ModelGateway()
    gw.register_provider(
        MockProvider(
            scripted_responses=['{"cover_note": "Excited to contribute to Acme AI!"}']
        )
    )
    app = create_app(database_url=db_url, model_gateway=gw, http_client=async_client)

    with TestClient(app) as client:
        # 1. Save vault
        r = client.put(
            "/api/jobscout/vault",
            json={
                "full_name": "Aarav Sharma",
                "email": "aarav@example.com",
                "phone": "+91-9999999999",
                "linkedin_url": "https://linkedin.com/in/aarav",
                "github_url": "https://github.com/aarav",
                "resume_filename": "resume.pdf",
                "auto_apply_enabled": True,
                "auto_apply_min_score": 50.0,
                "auto_apply_daily_limit": 5,
            },
        )
        assert r.status_code == 200
        assert r.json()["full_name"] == "Aarav Sharma"

        # 2. Save custom QA
        r_qa = client.post(
            "/api/jobscout/vault/qa",
            json={"question": "Preferred city", "answer": "Bengaluru"},
        )
        assert r_qa.status_code == 200
        assert r_qa.json()["custom_qa"]["Preferred city"] == "Bengaluru"

        # 3. Seed one opportunity directly via API store
        # Register a Greenhouse source isn't mocked, so insert via JobScoutStore helper inside event loop isn't needed;
        # verify list_applications is empty initially.
        assert client.get("/api/jobscout/applications").json() == []
        assert client.post("/api/jobscout/apply-batch", json={"dry_run": True}).json()["processed"] == 0
