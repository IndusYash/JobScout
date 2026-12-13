"""Unit tests for HackerNews, WeWorkRemotely, and Reddit hiring adapters."""

import json

import httpx

from applications.jobscout.sources.adapters import (
    HackerNewsHiringAdapter,
    RedditHiringAdapter,
    WeWorkRemotelyAdapter,
)


async def test_hackernews_hiring_adapter_parses_jobs_and_who_is_hiring() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if "tags=job" in url:
            return httpx.Response(
                200,
                text=json.dumps(
                    {
                        "hits": [
                            {
                                "objectID": "101",
                                "title": "Acme AI (YC S25) is hiring a Python Backend Engineer",
                                "url": "https://acme.ai/jobs/backend",
                            }
                        ]
                    }
                ),
            )
        if "tags=story" in url:
            return httpx.Response(
                200,
                text=json.dumps({"hits": [{"objectID": "999"}]}),
            )
        return httpx.Response(
            200,
            text=json.dumps(
                {
                    "children": [
                        {
                            "id": 1001,
                            "text": (
                                "BetaLabs | Backend Intern | Remote (India OK)"
                                '<p>Python, FastAPI, PostgreSQL. Apply: <a href="https://betalabs.dev/apply">here</a></p>'
                            ),
                        }
                    ]
                }
            ),
        )

    adapter = HackerNewsHiringAdapter()
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        items = await adapter.fetch({"max_comments": 5}, client=client)

    assert len(items) == 2
    assert items[0].company == "Acme AI (YC S25)"
    assert items[1].company == "BetaLabs"
    assert items[1].title == "Backend Intern"
    assert items[1].application_url == "https://betalabs.dev/apply"


async def test_weworkremotely_filters_us_only_and_splits_company() -> None:
    rss_xml = """<?xml version="1.0" encoding="UTF-8"?>
    <rss version="2.0"><channel><title>WWR</title>
      <item>
        <title>GlobalCo: Python Engineer</title>
        <link>https://weworkremotely.com/jobs/1</link>
        <description>Worldwide remote Python FastAPI role.</description>
      </item>
      <item>
        <title>USCo: Backend Dev</title>
        <link>https://weworkremotely.com/jobs/2</link>
        <description>US Only. Must reside in United States.</description>
      </item>
    </channel></rss>"""

    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, text=rss_xml)

    adapter = WeWorkRemotelyAdapter()
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        items = await adapter.fetch({}, client=client)

    assert len(items) == 1
    assert items[0].company == "GlobalCo"
    assert items[0].title == "Python Engineer"


async def test_reddit_hiring_adapter_skips_for_hire_posts() -> None:
    atom_xml = """<?xml version="1.0" encoding="UTF-8"?>
    <feed xmlns="http://www.w3.org/2005/Atom">
      <entry>
        <title>[Hiring] Backend Python Intern at StartupX</title>
        <link href="https://reddit.com/r/developersIndia/1"/>
        <summary>Looking for 2027 CSE fresher in Python and FastAPI.</summary>
      </entry>
      <entry>
        <title>[For Hire] Looking for Python work</title>
        <link href="https://reddit.com/r/forhire/2"/>
        <summary>Hire me please.</summary>
      </entry>
    </feed>"""

    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, text=atom_xml)

    adapter = RedditHiringAdapter()
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        items = await adapter.fetch({"subreddits": ["developersIndia"]}, client=client)

    assert len(items) == 1
    assert "Hiring" in items[0].title
    assert items[0].location == "India"
