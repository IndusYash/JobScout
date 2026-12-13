"""Deterministic HTML/JSON-LD extraction, normalization, and deduplication."""

from applications.jobscout.extraction.normalizer import (
    canonicalize_url,
    compute_content_hash,
    extract_experience_req,
    extract_graduation_years,
    extract_jsonld_job_postings,
    extract_skills_from_text,
    html_to_clean_text,
    normalize_raw_item,
)

__all__ = [
    "canonicalize_url",
    "compute_content_hash",
    "extract_experience_req",
    "extract_graduation_years",
    "extract_jsonld_job_postings",
    "extract_skills_from_text",
    "html_to_clean_text",
    "normalize_raw_item",
]
