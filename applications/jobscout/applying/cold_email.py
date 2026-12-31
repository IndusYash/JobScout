"""Extract recruiter emails from posts, draft/revise tailored cold emails, and send via SMTP."""

import asyncio
import os
import re
import smtplib
from email.message import EmailMessage
from pathlib import Path
from typing import Any

import httpx
from bs4 import BeautifulSoup
from pydantic import BaseModel

from applications.jobscout.applying.engine import detect_access_gate
from applications.jobscout.models import ApplicationVault, CandidateProfile
from framework.models.contracts import (
    AllProvidersUnavailableError,
    ModelMessage,
    ModelRequest,
)
from framework.models.gateway import ModelGateway

_EMAIL_RE = re.compile(r"[a-zA-Z0-9._%+\-]+@[a-zA-Z0-9.\-]+\.[a-zA-Z]{2,}")
_IGNORED_EMAIL_DOMAINS = {"sentry.io", "w3.org", "schema.org", "linkedin.com", "licdn.com"}
_IGNORED_SUFFIXES = (".png", ".jpg", ".jpeg", ".svg", ".gif", ".webp", ".css", ".js")


class _ColdEmailDraftSchema(BaseModel):
    subject: str
    body: str
    company_hint: str = ""
    role_hint: str = ""


class _ColdEmailReviseSchema(BaseModel):
    subject: str
    body: str


def extract_emails_from_text(text: str) -> list[str]:
    """Deterministically extract unique recruiter email addresses from post text."""
    found: list[str] = []
    seen: set[str] = set()
    for match in _EMAIL_RE.findall(text or ""):
        addr = match.strip().strip(".,;:()<>[]{}").lower()
        if addr in seen or addr.endswith(_IGNORED_SUFFIXES):
            continue
        domain = addr.split("@", 1)[-1]
        if domain in _IGNORED_EMAIL_DOMAINS:
            continue
        seen.add(addr)
        found.append(addr)
    return found


async def fetch_post_text_from_url(
    url: str, client: httpx.AsyncClient | None = None
) -> tuple[str, str | None]:
    """Fetch public post text from a URL; return (text, gate_reason_if_blocked)."""
    headers = {"User-Agent": "JobScout/0.1 (public-career-assistant)"}
    try:
        if client is not None:
            resp = await client.get(url, headers=headers, timeout=15.0, follow_redirects=True)
        else:
            async with httpx.AsyncClient(timeout=15.0, follow_redirects=True) as own:
                resp = await own.get(url, headers=headers)
    except httpx.HTTPError as exc:
        return "", f"fetch_failed: {exc}"

    html = resp.text[:300_000]
    gate = detect_access_gate(html, resp.status_code)
    if gate:
        return "", gate

    soup = BeautifulSoup(html, "html.parser")
    for tag in soup(["script", "style", "noscript"]):
        tag.decompose()

    # Prefer og:description / meta description if present (LinkedIn puts post text there when public)
    meta_parts: list[str] = []
    for attr in ("og:description", "description"):
        tag = soup.find("meta", attrs={"property": attr}) or soup.find("meta", attrs={"name": attr})
        if tag and tag.get("content"):
            meta_parts.append(str(tag["content"]).strip())

    body_text = " ".join(soup.get_text(" ").split())
    combined = "\n".join(dict.fromkeys([*meta_parts, body_text[:4000]])).strip()
    if len(combined) < 20:
        return "", "post_content_unavailable"
    return combined, None


def _fallback_draft(
    post_text: str, profile: CandidateProfile, vault: ApplicationVault
) -> dict[str, Any]:
    name = vault.full_name or profile.name
    skills = ", ".join(profile.skills[:5]) or "Python, AI, backend development"
    projects = ", ".join(p.get("name", "") for p in profile.projects[:2] if p.get("name"))
    proj_line = f" I have built projects including {projects}." if projects else ""
    links = [u for u in (vault.github_url, vault.linkedin_url, vault.portfolio_url) if u]
    links_line = ("\n" + " | ".join(links)) if links else ""

    subject = f"Application: {profile.degree} {profile.branch} ({profile.graduation_year}) — {name}"
    body = (
        f"Hi,\n\n"
        f"I came across your hiring post and would love to apply. "
        f"I am a {profile.degree} {profile.branch} ({profile.graduation_year}) student "
        f"with hands-on experience in {skills}.{proj_line}\n\n"
        f"I have attached my resume for your review and would be glad to connect "
        f"if my background fits what you are looking for.\n\n"
        f"Best regards,\n{name}"
        f"{links_line}"
    )
    return {
        "subject": subject,
        "body": body,
        "company_hint": "",
        "role_hint": "",
        "source": "template_draft",
    }


async def draft_cold_email(
    post_text: str,
    profile: CandidateProfile,
    vault: ApplicationVault,
    *,
    model_gateway: ModelGateway | None = None,
) -> dict[str, Any]:
    """Draft a tailored cold email from a recruiter post, grounded in profile & vault."""
    emails = extract_emails_from_text(post_text)
    if model_gateway and model_gateway.has_available_provider():
        projects_str = "; ".join(
            f"{p.get('name', '')} ({p.get('area', '')})" for p in profile.projects[:4]
        )
        links = [u for u in (vault.github_url, vault.linkedin_url, vault.portfolio_url) if u]
        prompt = (
            "Write a concise, genuine cold application email (under 140 words) replying to the hiring post below. "
            "Do NOT invent experience or achievements not listed in the candidate facts. Mention that the resume is attached.\n\n"
            f"Hiring Post:\n{post_text[:2500]}\n\n"
            f"Candidate Name: {vault.full_name or profile.name}\n"
            f"Education: {profile.degree} {profile.branch}, {profile.college}, batch {profile.graduation_year}\n"
            f"Experience: {profile.experience_years} years\n"
            f"Skills: {', '.join(profile.skills[:15])}\n"
            f"Projects: {projects_str}\n"
            f"Links: {', '.join(links)}\n"
            f"Resume Excerpt: {vault.resume_text[:1200]}"
        )
        try:
            resp = await model_gateway.generate(
                ModelRequest(
                    messages=[
                        ModelMessage(
                            role="system",
                            content='Return JSON matching: {"subject": str, "body": str, "company_hint": str, "role_hint": str}',
                        ),
                        ModelMessage(role="user", content=prompt),
                    ],
                    capability_tier="fast",
                    response_schema=_ColdEmailDraftSchema,
                    estimated_tokens=900,
                ),
                agent_id="jobscout-cold-email",
            )
            parsed = _ColdEmailDraftSchema.model_validate(resp.parsed_output or {})
            return {
                "to_emails": emails,
                "subject": parsed.subject.strip(),
                "body": parsed.body.strip(),
                "company_hint": parsed.company_hint.strip(),
                "role_hint": parsed.role_hint.strip(),
                "source": "llm_grounded",
            }
        except AllProvidersUnavailableError:
            pass

    fallback = _fallback_draft(post_text, profile, vault)
    return {"to_emails": emails, **fallback}


async def revise_cold_email(
    *,
    subject: str,
    body: str,
    instruction: str,
    post_text: str,
    profile: CandidateProfile,
    vault: ApplicationVault,
    model_gateway: ModelGateway | None = None,
) -> dict[str, Any]:
    """Revise an existing cold email draft based on natural-language feedback."""
    if model_gateway and model_gateway.has_available_provider():
        projects_str = "; ".join(
            f"{p.get('name', '')} ({p.get('area', '')})" for p in profile.projects[:4]
        )
        prompt = (
            "Update the draft cold email below according to the user's feedback. "
            "Keep facts strictly truthful to the candidate profile.\n\n"
            f"Current Subject: {subject}\n"
            f"Current Body:\n{body}\n\n"
            f"User Feedback / Revision Instruction: {instruction}\n\n"
            f"Original Post Snippet:\n{post_text[:1000]}\n\n"
            f"Candidate: {vault.full_name or profile.name}, skills: {', '.join(profile.skills[:12])}, projects: {projects_str}"
        )
        try:
            resp = await model_gateway.generate(
                ModelRequest(
                    messages=[
                        ModelMessage(
                            role="system",
                            content='Return JSON matching: {"subject": str, "body": str}',
                        ),
                        ModelMessage(role="user", content=prompt),
                    ],
                    capability_tier="fast",
                    response_schema=_ColdEmailReviseSchema,
                    estimated_tokens=800,
                ),
                agent_id="jobscout-cold-email-revise",
            )
            parsed = _ColdEmailReviseSchema.model_validate(resp.parsed_output or {})
            return {
                "subject": parsed.subject.strip(),
                "body": parsed.body.strip(),
                "source": "llm_revised",
            }
        except AllProvidersUnavailableError:
            pass

    # Deterministic fallback when no LLM provider is available
    updated_body = body.strip()
    inst_low = instruction.lower()
    if "short" in inst_low or "concise" in inst_low:
        paragraphs = [p.strip() for p in updated_body.split("\n\n") if p.strip()]
        if len(paragraphs) > 3:
            updated_body = "\n\n".join([paragraphs[0], paragraphs[1], paragraphs[-1]])
    else:
        updated_body = f"{updated_body}\n\nNote: {instruction.strip()}"
    return {"subject": subject.strip(), "body": updated_body, "source": "template_revised"}


def is_smtp_configured() -> bool:
    """Return True if SMTP credentials are present in environment variables."""
    return bool(
        os.getenv("SMTP_HOST", "").strip()
        and os.getenv("SMTP_USER", "").strip()
        and os.getenv("SMTP_PASSWORD", "").strip()
    )


def _send_smtp_sync(
    *,
    to_email: str,
    subject: str,
    body: str,
    resume_bytes: bytes | None,
    resume_filename: str | None,
) -> None:
    host = os.getenv("SMTP_HOST", "").strip()
    port = int(os.getenv("SMTP_PORT", "465").strip() or "465")
    user = os.getenv("SMTP_USER", "").strip()
    password = os.getenv("SMTP_PASSWORD", "").strip()
    sender = os.getenv("SMTP_FROM", "").strip() or user

    msg = EmailMessage()
    msg["From"] = sender
    msg["To"] = to_email
    msg["Subject"] = subject
    msg.set_content(body)

    if resume_bytes and resume_filename:
        lower = resume_filename.lower()
        subtype = "pdf" if lower.endswith(".pdf") else "octet-stream"
        msg.add_attachment(
            resume_bytes,
            maintype="application",
            subtype=subtype,
            filename=resume_filename,
        )

    if port == 465:
        with smtplib.SMTP_SSL(host, port, timeout=20) as smtp:
            smtp.login(user, password)
            smtp.send_message(msg)
    else:
        with smtplib.SMTP(host, port, timeout=20) as smtp:
            smtp.starttls()
            smtp.login(user, password)
            smtp.send_message(msg)


async def send_smtp_email(
    *,
    to_email: str,
    subject: str,
    body: str,
    resume_path: str | None = None,
    resume_bytes: bytes | None = None,
    resume_filename: str | None = None,
) -> dict[str, Any]:
    """Send a cold application email with optional resume attachment via SMTP."""
    if not is_smtp_configured():
        return {"sent": False, "error": "smtp_not_configured"}

    final_bytes = resume_bytes
    final_name = resume_filename
    if not final_bytes and resume_path:
        p = Path(resume_path)
        if p.is_file():
            final_bytes = p.read_bytes()
            final_name = final_name or p.name

    try:
        await asyncio.to_thread(
            _send_smtp_sync,
            to_email=to_email,
            subject=subject,
            body=body,
            resume_bytes=final_bytes,
            resume_filename=final_name,
        )
        return {"sent": True, "to_email": to_email, "attached_resume": final_name}
    except Exception as exc:  # noqa: BLE001
        return {"sent": False, "error": str(exc)}
