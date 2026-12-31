"""Tests for Telegram notification formatting and delivery."""

import httpx

from applications.jobscout.reporting.telegram import (
    format_application_update,
    format_batch_summary,
    format_discovery_summary,
    is_telegram_configured,
    send_telegram_message,
)


async def test_telegram_missing_and_mocked_send(monkeypatch):
    monkeypatch.delenv("TELEGRAM_BOT_TOKEN", raising=False)
    monkeypatch.delenv("TELEGRAM_CHAT_ID", raising=False)
    assert is_telegram_configured() is False
    res_missing = await send_telegram_message("hi")
    assert res_missing == {"sent": False, "error": "telegram_not_configured"}

    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "123:abc")
    monkeypatch.setenv("TELEGRAM_CHAT_ID", "99999")
    assert is_telegram_configured() is True

    captured: dict[str, object] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        captured["url"] = str(request.url)
        captured["body"] = request.content.decode("utf-8")
        return httpx.Response(200, json={"ok": True})

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        res_ok = await send_telegram_message("Applied: AI Intern @ Acme", client=client)

    assert res_ok == {"sent": True}
    assert "api.telegram.org/bot123:abc/sendMessage" in str(captured["url"])
    assert "Applied: AI Intern @ Acme" in str(captured["body"])


def test_telegram_formatters_concise_and_actionable():
    disc = format_discovery_summary(
        newly_added_count=3,
        total_count=12,
        funding_leads=[
            {
                "company": "NovaAgent AI",
                "title": "[Funding Lead] NovaAgent AI raises $1.2M seed",
                "canonical_url": "https://news.example/nova",
            }
        ],
    )
    assert "+3 new (12 total" in disc
    assert "NovaAgent AI" in disc
    assert "https://news.example/nova" in disc

    upd = format_application_update(
        company="Acme", title="AI Intern", status="SUBMITTED", url="https://jobs.acme/1"
    )
    assert "Applied: AI Intern @ Acme" in upd

    batch = format_batch_summary(
        [
            {"company": "Acme", "title": "AI Intern", "status": "SUBMITTED"},
            {
                "company": "Beta",
                "title": "ML Engineer",
                "status": "HANDOFF_REQUIRED",
                "reason": "captcha_detected",
                "application_url": "https://beta.example/apply",
            },
        ]
    )
    assert "1 applied, 1 need your action" in batch
    assert "captcha_detected" in batch
    assert "https://beta.example/apply" in batch
