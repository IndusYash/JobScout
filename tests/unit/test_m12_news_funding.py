"""Tests for 2027 batch hiring news and newly funded CS/AI startup radar."""

import httpx

from applications.jobscout.matching.engine import EligibilityEngine
from applications.jobscout.models import EligibilityStatus, NormalizedOpportunity, SourceType
from applications.jobscout.profile.seed import default_mmmut_2027_profile
from applications.jobscout.sources.adapters import HiringNewsRssAdapter

_FAKE_RSS = """<?xml version="1.0" encoding="UTF-8"?>
<rss version="2.0">
  <channel>
    <title>Google News</title>
    <item>
      <title>NovaAgent AI raises $1.2M pre-seed round to build LLM agents - TechCrunch</title>
      <link>https://news.example/novaagent-funding</link>
      <description>Tiny Bengaluru AI agent startup raises pre-seed funding.</description>
      <pubDate>Tue, 31 Dec 2026 10:00:00 GMT</pubDate>
    </item>
  </channel>
</rss>
"""


async def test_hiring_news_rss_adapter_extracts_funding_lead():
    def handler(_req: httpx.Request) -> httpx.Response:
        return httpx.Response(200, text=_FAKE_RSS)

    adapter = HiringNewsRssAdapter()
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        items = await adapter.fetch(
            {"mode": "funding", "queries": ["AI startup pre-seed India"]},
            client=client,
        )

    assert len(items) == 1
    lead = items[0]
    assert lead.company == "NovaAgent AI"
    assert lead.title.startswith("[Funding Lead]")
    assert lead.employment_type == "funding_lead"
    assert lead.metadata["kind"] == "funding_lead"

    # Funding lead must stay eligible in EligibilityEngine
    profile = default_mmmut_2027_profile()
    opp = NormalizedOpportunity(
        canonical_url=lead.source_url,
        content_hash="novaagent123",
        company=lead.company,
        title=lead.title,
        description=lead.raw_text,
        location=lead.location,
        work_mode=lead.work_mode,
        employment_type=lead.employment_type,
        source_url=lead.source_url,
        source_type=SourceType.JOB_BOARD,
        raw_metadata=lead.metadata,
    )
    res = EligibilityEngine().assess(profile, opp)
    assert res.eligibility_status == EligibilityStatus.ELIGIBLE
