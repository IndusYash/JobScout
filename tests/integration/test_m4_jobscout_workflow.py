"""End-to-end integration test for JobScout running on Agentic Harness without external LLMs."""

import json
from pathlib import Path

import httpx
import pytest

from applications.jobscout.models import SourceType, UserOpportunityStatus, VerificationStatus
from applications.jobscout.store import JobScoutStore
from applications.jobscout.workflow import build_jobscout_runtime, run_daily_discovery
from framework.state.store import StateStore
from framework.tasks.state_machine import SessionStatus


@pytest.fixture
async def stores(tmp_path: Path) -> tuple[StateStore, JobScoutStore]:
    db_file = tmp_path / "jobscout_m4.db"
    state_store = StateStore(f"sqlite+aiosqlite:///{db_file.as_posix()}")
    await state_store.init_db()
    job_store = JobScoutStore(state_store)
    yield state_store, job_store
    await state_store.close()


async def test_jobscout_daily_discovery_end_to_end_offline(
    stores: tuple[StateStore, JobScoutStore],
) -> None:
    state_store, job_store = stores

    await job_store.register_source(
        name="greenhouse:acme",
        source_type=SourceType.JOB_BOARD.value,
        adapter_name="greenhouse",
        base_url="https://boards-api.greenhouse.io/v1/boards/acme/jobs",
        config={"board_token": "acme", "company": "Acme AI"},
    )

    def mock_http(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if "boards-api.greenhouse.io" in url:
            return httpx.Response(
                200,
                text=json.dumps(
                    {
                        "jobs": [
                            {
                                "id": 101,
                                "title": "Graduate Python & AI Engineer",
                                "absolute_url": "https://acme.example/jobs/101?utm_source=gh",
                                "location": {"name": "Remote - India"},
                                "content": (
                                    "<p>2027 CSE graduates. Python, FastAPI, PostgreSQL, "
                                    "LangChain, RAG. Freshers welcome.</p>"
                                ),
                                "updated_at": "2026-12-13T08:00:00Z",
                            },
                            {
                                "id": 102,
                                "title": "Staff Infrastructure Engineer",
                                "absolute_url": "https://acme.example/jobs/102",
                                "location": {"name": "Bengaluru"},
                                "content": "<p>Requires 6+ years of experience in Go.</p>",
                                "updated_at": "2026-12-12T08:00:00Z",
                            },
                        ]
                    }
                ),
            )
        if "acme.example/jobs/101" in url:
            return httpx.Response(200, text="<html><body>Apply for Graduate Python & AI Engineer</body></html>")
        return httpx.Response(404)

    async with httpx.AsyncClient(transport=httpx.MockTransport(mock_http)) as client:
        runtime = build_jobscout_runtime(state_store, job_store, http_client=client)
        session_id = await run_daily_discovery(runtime, user_id="local-default-user")

    session = await state_store.get_session(session_id)
    assert session is not None
    assert session.status == SessionStatus.COMPLETED

    opps = await job_store.list_user_opportunities("local-default-user")
    assert len(opps) == 2

    grad_opp = next(o for o in opps if "Graduate" in o["title"])
    assert grad_opp["canonical_url"] == "https://acme.example/jobs/101"
    assert grad_opp["verification_status"] == VerificationStatus.VERIFIED_OPEN.value
    assert grad_opp["eligibility_status"] == "ELIGIBLE"

    # User marks it as SAVED and adds notes; re-running discovery must preserve user tracker state
    await job_store.update_user_opportunity_status(
        "local-default-user",
        grad_opp["opportunity_id"],
        UserOpportunityStatus.SAVED,
        notes="Apply this weekend",
    )

    async with httpx.AsyncClient(transport=httpx.MockTransport(mock_http)) as client:
        runtime2 = build_jobscout_runtime(state_store, job_store, http_client=client)
        await run_daily_discovery(runtime2, user_id="local-default-user")

    opps_after = await job_store.list_user_opportunities("local-default-user")
    grad_after = next(o for o in opps_after if "Graduate" in o["title"])
    assert grad_after["user_status"] == UserOpportunityStatus.SAVED.value
    assert grad_after["notes"] == "Apply this weekend"
