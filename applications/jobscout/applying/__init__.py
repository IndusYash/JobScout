"""Autonomous application drafting, Q&A answering, and submission adapters."""

from applications.jobscout.applying.answer_engine import RecruiterAnswerEngine
from applications.jobscout.applying.engine import (
    ApplicationEngine,
    PortalClassification,
    classify_portal,
    detect_access_gate,
    extract_form_fields_from_html,
)

__all__ = [
    "ApplicationEngine",
    "PortalClassification",
    "RecruiterAnswerEngine",
    "classify_portal",
    "detect_access_gate",
    "extract_form_fields_from_html",
]
