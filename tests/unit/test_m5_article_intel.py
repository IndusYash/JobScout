"""Unit tests for M5: Article intelligence multi-vacancy splitting and LLM escalation."""

from datetime import datetime, timezone

from applications.jobscout.extraction.article_intel import ArticleIntelligenceExtractor
from applications.jobscout.models import RawDiscoveredItem, SourceType
from framework.budgets.manager import BudgetManager
from framework.models.gateway import ModelGateway
from framework.models.providers import MockProvider
from framework.policies.engine import ExecutionPolicyEngine


async def test_article_deterministic_link_splitting_avoids_llm() -> None:
    bm = BudgetManager()
    gw = ModelGateway(budget_manager=bm)
    gw.register_provider(
        MockProvider(name="mock", scripted_responses=[{"vacancies": []}])
    )
    policy = ExecutionPolicyEngine(budget_manager=bm)
    extractor = ArticleIntelligenceExtractor(policy_engine=policy, model_gateway=gw)

    pub_date = datetime(2026, 12, 10, tzinfo=timezone.utc)
    article = RawDiscoveredItem(
        source_name="tech-news",
        source_type=SourceType.ARTICLE,
        source_url="https://news.example/fresher-drives-dec-2026",
        title="Top 2027 Graduate Hiring Drives This Week",
        raw_html="""
        <ul>
          <li>Acme AI - <a href="https://boards.greenhouse.io/acme/jobs/11">Graduate Python Engineer</a></li>
          <li>Beta Labs - <a href="https://jobs.lever.co/beta/22">Backend Developer Intern</a></li>
        </ul>
        """,
        article_published_at=pub_date,
    )

    vacancies = await extractor.extract_vacancies(article)
    assert len(vacancies) == 2
    assert vacancies[0].company == "Acme AI"
    assert vacancies[0].application_url == "https://boards.greenhouse.io/acme/jobs/11"
    assert vacancies[0].article_published_at == pub_date
    assert vacancies[0].published_at is None  # Article date never treated as vacancy date
    assert bm.get_usage("global").llm_calls == 0  # Zero LLM calls used!


async def test_article_escalates_to_llm_when_unstructured() -> None:
    bm = BudgetManager()
    gw = ModelGateway(budget_manager=bm)
    gw.register_provider(
        MockProvider(
            name="mock",
            scripted_responses=[
                {
                    "vacancies": [
                        {
                            "company": "NovaTech",
                            "title": "AI Engineer Graduate",
                            "application_url": "https://novatech.example/careers/ai-grad",
                            "location": "Bengaluru",
                            "summary": "2027 CSE graduates with Python & LangGraph",
                            "grad_years": [2027],
                        },
                        {
                            "company": "CloudGrid",
                            "title": "Backend Intern",
                            "application_url": None,
                            "location": "Remote",
                            "summary": "FastAPI & PostgreSQL internship",
                            "grad_years": [2027],
                        },
                    ]
                }
            ],
        )
    )
    policy = ExecutionPolicyEngine(budget_manager=bm)
    extractor = ArticleIntelligenceExtractor(policy_engine=policy, model_gateway=gw)

    article = RawDiscoveredItem(
        source_name="startup-digest",
        source_type=SourceType.ARTICLE,
        source_url="https://digest.example/startup-hiring",
        title="Indian Startups Hiring 2027 Graduates",
        raw_text="NovaTech is hiring AI Engineer Graduates in Bengaluru. CloudGrid has Backend Intern openings.",
        article_published_at=datetime(2026, 12, 12, tzinfo=timezone.utc),
    )

    vacancies = await extractor.extract_vacancies(article, session_id="s-art")
    assert len(vacancies) == 2
    assert vacancies[0].company == "NovaTech"
    assert vacancies[1].company == "CloudGrid"
    assert vacancies[1].application_url is None
    assert bm.get_usage("session:s-art").llm_calls == 1


async def test_article_degrades_gracefully_without_llm() -> None:
    policy = ExecutionPolicyEngine()
    extractor = ArticleIntelligenceExtractor(policy_engine=policy, model_gateway=None)
    article = RawDiscoveredItem(
        source_name="startup-digest",
        source_type=SourceType.ARTICLE,
        source_url="https://digest.example/startup-hiring",
        title="Startups Hiring 2027 Graduates",
        raw_text="Unstructured hiring announcement with no links.",
    )
    vacancies = await extractor.extract_vacancies(article)
    assert vacancies == []
