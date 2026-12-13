"""Unit tests for India-friendly remote and Indian job portal adapters."""

import json

import httpx

from applications.jobscout.sources.adapters import (
    HimalayasAdapter,
    JobicyAdapter,
    JobSpyAdapter,
    RemotiveAdapter,
)


async def test_himalayas_filters_us_only_restrictions() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.params["worldwide"] == "true"
        assert request.url.params["q"] == "python"
        return httpx.Response(
            200,
            text=json.dumps(
                {
                    "jobs": [
                        {
                            "title": "Python Engineer",
                            "companyName": "GlobalCorp",
                            "applicationLink": "https://global.example/1",
                            "locationRestrictions": ["Worldwide"],
                            "description": "<p>Python FastAPI</p>",
                        },
                        {
                            "title": "US Backend Dev",
                            "companyName": "USOnlyCorp",
                            "applicationLink": "https://us.example/2",
                            "locationRestrictions": ["United States"],
                            "description": "<p>US residents only</p>",
                        },
                    ]
                }
            ),
        )

    adapter = HimalayasAdapter()
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        items = await adapter.fetch(
            {"profile": {"skills": ["Python"], "target_roles": ["Python Engineer"]}},
            client=client,
        )

    assert len(items) == 1
    assert items[0].company == "GlobalCorp"


async def test_remotive_filters_us_only_when_india_friendly() -> None:
    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            text=json.dumps(
                {
                    "jobs": [
                        {
                            "id": 1,
                            "title": "AI Engineer",
                            "company_name": "RemoteCo",
                            "url": "https://remotive.com/1",
                            "candidate_required_location": "Worldwide",
                            "description": "<p>LangChain</p>",
                        },
                        {
                            "id": 2,
                            "title": "Staff Eng",
                            "company_name": "USCo",
                            "url": "https://remotive.com/2",
                            "candidate_required_location": "USA Only",
                            "description": "<p>Python</p>",
                        },
                    ]
                }
            ),
        )

    adapter = RemotiveAdapter()
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        items = await adapter.fetch({"india_friendly": True}, client=client)

    assert len(items) == 1
    assert items[0].company == "RemoteCo"


async def test_jobicy_fetches_apac_and_anywhere() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        geo = request.url.params.get("geo")
        return httpx.Response(
            200,
            text=json.dumps(
                {
                    "jobs": [
                        {
                            "id": 10 if geo == "apac" else 20,
                            "jobTitle": f"Backend Dev ({geo})",
                            "companyName": "APAC Labs",
                            "url": f"https://jobicy.com/{geo}",
                            "jobGeo": geo,
                            "jobDescription": "<p>Python PostgreSQL</p>",
                        }
                    ]
                }
            ),
        )

    adapter = JobicyAdapter()
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        items = await adapter.fetch({"geos": ["apac", "anywhere"]}, client=client)

    assert len(items) == 2


async def test_jobspy_adapter_maps_indian_portal_rows() -> None:
    def fake_scrape(**kwargs):
        assert kwargs["country_indeed"] == "India"
        return [
            {
                "site": "naukri",
                "title": "Python Developer (Fresher)",
                "company": "FinTech India",
                "location": "Bengaluru",
                "job_url": "https://naukri.com/job/123",
                "description": "Python FastAPI PostgreSQL",
                "is_remote": False,
            }
        ]

    adapter = JobSpyAdapter(scrape_fn=fake_scrape)
    items = await adapter.fetch({"profile": {"target_roles": ["Python Developer"]}})
    assert len(items) == 1
    assert items[0].source_name == "jobspy:naukri"
    assert items[0].company == "FinTech India"
