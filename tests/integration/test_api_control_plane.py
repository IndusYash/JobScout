"""Integration tests for the FastAPI Control Plane and JobScout API."""

import json
from pathlib import Path

import httpx

from api.app import create_app


async def test_api_end_to_end_control_plane(tmp_path: Path) -> None:
    db_file = tmp_path / "api_test.db"

    def mock_http(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if "boards-api.greenhouse.io" in url:
            return httpx.Response(
                200,
                text=json.dumps(
                    {
                        "jobs": [
                            {
                                "id": 1,
                                "title": "Python Backend Developer (2027)",
                                "absolute_url": "https://acme.example/jobs/1",
                                "location": {"name": "Remote"},
                                "content": "<p>Python, FastAPI, PostgreSQL, Docker. Freshers.</p>",
                                "updated_at": "2026-12-13T08:00:00Z",
                            }
                        ]
                    }
                ),
            )
        return httpx.Response(200, text="<html><body>Apply now</body></html>")

    async with httpx.AsyncClient(transport=httpx.MockTransport(mock_http)) as mock_net:
        app = create_app(
            database_url=f"sqlite+aiosqlite:///{db_file.as_posix()}",
            http_client=mock_net,
        )
        async with app.router.lifespan_context(app):
            transport = httpx.ASGITransport(app=app)
            async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
                # Health
                r_health = await client.get("/api/health")
                assert r_health.status_code == 200
                assert r_health.json()["status"] == "ok"

                # Profile seeded automatically
                r_prof = await client.get("/api/jobscout/profile")
                assert r_prof.status_code == 200
                assert r_prof.json()["graduation_year"] == 2027

                # Register source & trigger discovery
                r_src = await client.post(
                    "/api/jobscout/sources",
                    json={
                        "name": "greenhouse:acme",
                        "source_type": "JOB_BOARD",
                        "adapter_name": "greenhouse",
                        "base_url": "https://boards-api.greenhouse.io/v1/boards/acme/jobs",
                        "config": {"board_token": "acme", "company": "Acme"},
                    },
                )
                assert r_src.status_code == 200

                r_disc = await client.post("/api/jobscout/discover")
                assert r_disc.status_code == 200
                session_id = r_disc.json()["session_id"]
                assert r_disc.json()["status"] == "COMPLETED"

                # Opportunities & tracker update
                r_opps = await client.get("/api/jobscout/opportunities")
                assert r_opps.status_code == 200
                opps = r_opps.json()
                assert len(opps) == 1
                opp_id = opps[0]["opportunity_id"]

                r_patch = await client.patch(
                    f"/api/jobscout/opportunities/{opp_id}",
                    json={"user_status": "APPLIED", "notes": "Submitted via API"},
                )
                assert r_patch.status_code == 200

                # Digest & Session traces
                r_digests = await client.get("/api/jobscout/digests")
                assert r_digests.status_code == 200
                assert len(r_digests.json()) == 1

                r_sess = await client.get(f"/api/sessions/{session_id}")
                assert r_sess.status_code == 200
                assert len(r_sess.json()["tasks"]) == 3
                assert len(r_sess.json()["traces"]) >= 5

                # Benchmarks endpoint
                r_bench = await client.post("/api/benchmarks/run")
                assert r_bench.status_code == 200
                assert r_bench.json()["task_completion_rate"] == 1.0
