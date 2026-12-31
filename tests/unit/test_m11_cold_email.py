"""Tests for cold email extraction, drafting, conversational revision, and SMTP sending."""

from unittest.mock import MagicMock, patch

from fastapi.testclient import TestClient

from api.app import create_app
from applications.jobscout.applying.cold_email import (
    extract_emails_from_text,
    send_smtp_email,
)
from framework.models.gateway import ModelGateway
from framework.models.providers import MockProvider


def test_extract_emails_filters_assets_and_deduplicates():
    text = (
        "We are hiring an AI Engineer! Send your resume to Hiring@Acme.AI, "
        "hr@acme.ai, or hiring@acme.ai. Ignore logo@2x.png and noreply@linkedin.com."
    )
    emails = extract_emails_from_text(text)
    assert emails == ["hiring@acme.ai", "hr@acme.ai"]


async def test_send_smtp_email_handles_missing_and_mocked_smtp(monkeypatch):
    monkeypatch.delenv("SMTP_HOST", raising=False)
    monkeypatch.delenv("SMTP_USER", raising=False)
    monkeypatch.delenv("SMTP_PASSWORD", raising=False)

    res_missing = await send_smtp_email(
        to_email="hr@acme.ai", subject="Hi", body="Hello"
    )
    assert res_missing["sent"] is False
    assert res_missing["error"] == "smtp_not_configured"

    monkeypatch.setenv("SMTP_HOST", "smtp.gmail.com")
    monkeypatch.setenv("SMTP_PORT", "465")
    monkeypatch.setenv("SMTP_USER", "me@gmail.com")
    monkeypatch.setenv("SMTP_PASSWORD", "app-password")

    mock_smtp = MagicMock()
    mock_smtp.__enter__.return_value = mock_smtp
    with patch("applications.jobscout.applying.cold_email.smtplib.SMTP_SSL", return_value=mock_smtp):
        res_ok = await send_smtp_email(
            to_email="hr@acme.ai",
            subject="AI Engineer Application",
            body="Attached my resume.",
            resume_bytes=b"%PDF-1.4 fake",
            resume_filename="resume.pdf",
        )
    assert res_ok["sent"] is True
    assert res_ok["attached_resume"] == "resume.pdf"
    mock_smtp.login.assert_called_once_with("me@gmail.com", "app-password")
    mock_smtp.send_message.assert_called_once()


def test_api_cold_email_draft_revise_and_send(tmp_path, monkeypatch):
    db_url = f"sqlite+aiosqlite:///{tmp_path / 'cold_email.db'}"
    gw = ModelGateway()
    gw.register_provider(
        MockProvider(
            scripted_responses=[
                '{"subject": "AI Engineer Intern Application", "body": "Hi, I built FinChat with LangGraph.", "company_hint": "Acme AI", "role_hint": "AI Engineer Intern"}',
                '{"subject": "AI Engineer Intern — FinChat Builder", "body": "Hi, short version: built FinChat RAG with FastAPI & LangGraph. Resume attached."}',
            ]
        )
    )
    app = create_app(database_url=db_url, model_gateway=gw)

    with TestClient(app) as client:
        r_draft = client.post(
            "/api/jobscout/cold-email/draft",
            json={"post_text": "Hiring AI Engineer Intern at Acme AI. Mail hiring@acme.ai"},
        )
        assert r_draft.status_code == 200
        draft = r_draft.json()
        assert draft["to_emails"] == ["hiring@acme.ai"]
        assert draft["source"] == "llm_grounded"
        assert "FinChat" in draft["body"]

        r_rev = client.post(
            "/api/jobscout/cold-email/revise",
            json={
                "subject": draft["subject"],
                "body": draft["body"],
                "instruction": "make it shorter and put FinChat in the subject",
                "post_text": draft["post_text"],
            },
        )
        assert r_rev.status_code == 200
        rev = r_rev.json()
        assert rev["source"] == "llm_revised"
        assert "FinChat" in rev["subject"]

        monkeypatch.delenv("SMTP_HOST", raising=False)
        r_send = client.post(
            "/api/jobscout/cold-email/send",
            data={"to_email": "hiring@acme.ai", "subject": rev["subject"], "body": rev["body"]},
            files={"file": ("resume.pdf", b"%PDF-1.4 test", "application/pdf")},
        )
        assert r_send.status_code == 200
        assert r_send.json()["error"] == "smtp_not_configured"
