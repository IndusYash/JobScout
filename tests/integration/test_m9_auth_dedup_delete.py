"""Integration tests for user auth, per-account isolation, similarity deduplication, and job deletion."""

import json
from pathlib import Path

import httpx

from api.app import create_app


async def test_auth_isolation_similarity_dedup_and_delete(tmp_path: Path) -> None:
    db_file = tmp_path / "portal_test.db"
    search_round = {"n": 1}

    def mock_http(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if "boards-api.greenhouse.io" in url:
            if search_round["n"] == 1:
                jobs = [
                    {
                        "id": 1,
                        "title": "Graduate Python Developer",
                        "absolute_url": "https://boards.greenhouse.io/acme/jobs/1",
                        "location": {"name": "Bengaluru, India"},
                        "content": "<p>Python, FastAPI, PostgreSQL. 2027 freshers.</p>",
                    }
                ]
            else:
                # Near-duplicate on a different URL + 1 genuinely new job
                jobs = [
                    {
                        "id": 99,
                        "title": "Graduate Python Developer (2027)",
                        "absolute_url": "https://boards.greenhouse.io/acme/jobs/99",
                        "location": {"name": "Bengaluru, India"},
                        "content": "<p>Python, FastAPI, PostgreSQL. 2027 freshers.</p>",
                    },
                    {
                        "id": 2,
                        "title": "Backend Intern",
                        "absolute_url": "https://boards.greenhouse.io/acme/jobs/2",
                        "location": {"name": "Remote"},
                        "content": "<p>Python, Docker internship.</p>",
                    },
                ]
            return httpx.Response(200, text=json.dumps({"jobs": jobs}))
        return httpx.Response(200, text="<html><body>Apply now</body></html>")

    async with httpx.AsyncClient(transport=httpx.MockTransport(mock_http)) as mock_net:
        app = create_app(
            database_url=f"sqlite+aiosqlite:///{db_file.as_posix()}",
            http_client=mock_net,
        )
        async with (
            app.router.lifespan_context(app),
            httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app), base_url="http://test"
            ) as client,
        ):
                # 1. Register User A & test wrong password login
                r_reg = await client.post(
                    "/api/auth/register",
                    json={"email": "alice@example.com", "password": "secret123", "display_name": "Alice"},
                )
                assert r_reg.status_code == 200
                token_a = r_reg.json()["token"]

                r_bad = await client.post(
                    "/api/auth/login",
                    json={"email": "alice@example.com", "password": "wrongpassword"},
                )
                assert r_bad.status_code == 401

                headers_a = {"Authorization": f"Bearer {token_a}"}
                r_me = await client.get("/api/auth/me", headers=headers_a)
                assert r_me.status_code == 200
                assert r_me.json()["email"] == "alice@example.com"

                # Register User B (isolated account)
                r_reg_b = await client.post(
                    "/api/auth/register",
                    json={"email": "bob@example.com", "password": "secret123", "display_name": "Bob"},
                )
                headers_b = {"Authorization": f"Bearer {r_reg_b.json()['token']}"}

                # Register a mock Greenhouse source
                await client.post(
                    "/api/jobscout/sources",
                    json={
                        "name": "greenhouse:acme",
                        "source_type": "JOB_BOARD",
                        "adapter_name": "greenhouse",
                        "base_url": "https://boards-api.greenhouse.io/v1/boards/acme/jobs",
                        "config": {"board_token": "acme", "company": "Acme"},
                    },
                    headers=headers_a,
                )

                # Round 1 discovery for Alice
                r_d1 = await client.post("/api/jobscout/discover", headers=headers_a)
                assert r_d1.status_code == 200
                assert r_d1.json()["newly_added_count"] == 1

                # Bob still has 0 jobs in his isolated inbox
                r_bob_opps = await client.get("/api/jobscout/opportunities", headers=headers_b)
                assert r_bob_opps.json() == []

                # Alice deletes the job
                opps_a = (await client.get("/api/jobscout/opportunities", headers=headers_a)).json()
                assert len(opps_a) == 1
                del_id = opps_a[0]["opportunity_id"]
                r_del = await client.delete(
                    f"/api/jobscout/opportunities/{del_id}", headers=headers_a
                )
                assert r_del.status_code == 200
                assert (await client.get("/api/jobscout/opportunities", headers=headers_a)).json() == []

                # Round 2 discovery: near-duplicate of deleted job is merged (NOT resurrected!),
                # and only the 1 genuinely new job appears!
                search_round["n"] = 2
                r_d2 = await client.post("/api/jobscout/discover", headers=headers_a)
                assert r_d2.status_code == 200
                assert r_d2.json()["newly_added_count"] == 1

                opps_a2 = (await client.get("/api/jobscout/opportunities", headers=headers_a)).json()
                assert len(opps_a2) == 1
                assert opps_a2[0]["title"] == "Backend Intern"
