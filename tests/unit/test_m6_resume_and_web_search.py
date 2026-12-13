"""Unit and API tests for deterministic resume parsing and autonomous web search."""

from pathlib import Path

import httpx

from api.app import create_app
from applications.jobscout.models import SourceType
from applications.jobscout.profile.resume_parser import parse_resume_text
from applications.jobscout.sources.web_search import (
    WebSearchAdapter,
    build_profile_search_queries,
)


def test_deterministic_resume_parser_extracts_skills_education_and_roles() -> None:
    resume = """
    Aarav Sharma
    B.Tech in Computer Science and Engineering (2023 - 2027)
    MMMUT Gorakhpur
    Skills: Python, FastAPI, PostgreSQL, Docker, LangChain, RAG, React, REST APIs
    Projects: Built autonomous AI agents and backend microservices.
    """
    profile = parse_resume_text(resume)
    assert profile.name == "Aarav Sharma"
    assert profile.degree == "B.Tech"
    assert profile.branch == "CSE"
    assert profile.graduation_year == 2027
    assert profile.experience_years == 0
    assert "Python" in profile.skills
    assert "FastAPI" in profile.skills
    assert "LangChain" in profile.skills
    assert "Backend Developer" in profile.target_roles
    assert "AI Engineer" in profile.target_roles


async def test_autonomous_web_search_adapter_classifies_ats_and_articles() -> None:
    profile = parse_resume_text(
        "Priya Verma\nB.Tech CSE 2027\nSkills: Python, FastAPI, PostgreSQL, Docker"
    )
    queries = build_profile_search_queries(profile)
    assert len(queries) == 6
    assert any("boards.greenhouse.io" in q["query"] for q in queries)
    assert any("internshala.com" in q["query"] for q in queries)

    def fake_search(query: str, _max_results: int) -> list[dict[str, str]]:
        if "greenhouse" in query:
            return [
                {
                    "title": "Graduate Python Developer - Acme",
                    "href": "https://boards.greenhouse.io/acme/jobs/99",
                    "body": "Python FastAPI fresher role",
                }
            ]
        if "hiring" in query:
            return [
                {
                    "title": "2027 Off-Campus Hiring Drive",
                    "href": "https://news.example/2027-hiring",
                    "body": "Multiple companies hiring 2027 freshers",
                }
            ]
        return []

    def mock_http(request: httpx.Request) -> httpx.Response:
        if "greenhouse.io" in str(request.url):
            return httpx.Response(
                200,
                text="<html><body><h1>Graduate Python Developer</h1><p>Python, FastAPI</p></body></html>",
                headers={"content-type": "text/html"},
            )
        return httpx.Response(
            200,
            text="<html><body><p>Hiring freshers 2027</p></body></html>",
            headers={"content-type": "text/html"},
        )

    adapter = WebSearchAdapter(search_fn=fake_search)
    async with httpx.AsyncClient(transport=httpx.MockTransport(mock_http)) as client:
        items = await adapter.fetch(
            {"profile": profile.model_dump(mode="json")}, client=client
        )

    assert len(items) == 2
    gh = next(i for i in items if "greenhouse" in i.source_url)
    art = next(i for i in items if "news.example" in i.source_url)
    assert gh.source_type == SourceType.JOB_BOARD
    assert art.source_type == SourceType.ARTICLE


async def test_api_parse_resume_endpoint(tmp_path: Path) -> None:
    db_file = tmp_path / "resume_api.db"
    app = create_app(database_url=f"sqlite+aiosqlite:///{db_file.as_posix()}")
    async with app.router.lifespan_context(app), httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        resp = await client.post(
            "/api/jobscout/profile/parse-resume",
            data={
                "resume_text": (
                    "Rohan Gupta\nB.Tech CSE 2027\n"
                    "Skills: Python, Java, FastAPI, PostgreSQL, Docker, Machine Learning"
                )
            },
        )
        assert resp.status_code == 200
        data = resp.json()
        assert data["name"] == "Rohan Gupta"
        assert data["graduation_year"] == 2027
        assert "FastAPI" in data["skills"]
