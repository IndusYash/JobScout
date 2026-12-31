"""Structured eligibility and ranking engine (rule-based + optional local embeddings)."""

import math
import re

from applications.jobscout.models import (
    CandidateProfile,
    EligibilityAssessment,
    EligibilityStatus,
    NormalizedOpportunity,
)

_SENIOR_TITLE_RE = re.compile(
    r"\b(senior|sr\.?|staff|principal|lead|manager|director|architect|head of|vp|iii|sde[\s\-]?(?:2|3|ii|iii)|l4|l5)\b",
    re.IGNORECASE,
)
_FRESHER_MARKER_RE = re.compile(
    r"\b(fresher|freshers|new grad|graduate|intern|internship|entry[\s\-]?level|trainee|apprentice|0[\s\-]+to[\s\-]+1|0[\s\-]+1\s*yrs?)\b",
    re.IGNORECASE,
)
_AI_ROLE_RE = re.compile(
    r"\b(ai|artificial intelligence|ml|machine learning|llm|genai|generative ai|agentic|rag|nlp|computer vision|deep learning|applied scientist|data scientist|data engineer)\b",
    re.IGNORECASE,
)
_CS_GENERAL_ROLE_RE = re.compile(
    r"\b(software|sde|swe|backend|front[\s\-]?end|full[\s\-]?stack|platform|devops|cloud|sre|systems|security|cyber|database|api|python|node|react|typescript|go|rust|c\+\+|sdet|qa|automation)\b",
    re.IGNORECASE,
)
_LEARN_ON_JOB_ROLE_RE = re.compile(
    r"\b(java|spring|android|ios|swift|kotlin|flutter|react native|mobile|app developer)\b",
    re.IGNORECASE,
)
_INDIA_LOC_RE = re.compile(
    r"\b(india|bengaluru|bangalore|hyderabad|pune|delhi|ncr|noida|gurgaon|gurugram|mumbai|chennai|kolkata|ahmedabad|jaipur|kochi|chandigarh|indore|lucknow|gorakhpur|remote\s*[-–]?\s*india)\b",
    re.IGNORECASE,
)
_RESTRICTED_REGION_RE = re.compile(
    r"\b(us only|usa only|u\.s\. only|united states only|us-only|north america only|canada only|uk only|europe only|eu only|emea only|latam only|americas only|germany|berlin|munich|hamburg|reichartshausen|france|paris|london|uk|united kingdom|spain|italy|poland|netherlands|australia only|brazil|mexico)\b",
    re.IGNORECASE,
)
_GLOBAL_REMOTE_RE = re.compile(
    r"\b(worldwide|anywhere|global|international|apac|asia|remote\s*global|work from anywhere)\b",
    re.IGNORECASE,
)
_UNPAID_RE = re.compile(
    r"\b(unpaid|non[\s\-]?paid|no\s+stipend|without\s+stipend|without\s+pay|uncompensated|volunteer(?:ing)?\s+(?:role|intern|internship|position)|stipend\s*[:\-]?\s*(?:nil|none|n/a|0|rs\.?\s*0|inr\s*0|₹\s*0|\$\s*0))\b",
    re.IGNORECASE,
)


def _tokenize(text: str) -> set[str]:
    return set(re.findall(r"[a-z0-9\+\#]+", text.lower()))


def _token_cosine_similarity(text_a: str, text_b: str) -> float:
    toks_a = _tokenize(text_a)
    toks_b = _tokenize(text_b)
    if not toks_a or not toks_b:
        return 0.0
    overlap = len(toks_a & toks_b)
    return overlap / math.sqrt(len(toks_a) * len(toks_b))


class EligibilityEngine:
    """Evaluates candidate eligibility and computes explainable match scores."""

    def __init__(self, use_local_embeddings: bool = False) -> None:
        self._embedder = None
        if use_local_embeddings:
            try:
                from fastembed import TextEmbedding  # type: ignore[import-not-found]

                self._embedder = TextEmbedding(model_name="BAAI/bge-small-en-v1.5")
            except ImportError:
                self._embedder = None

    def _semantic_similarity(self, profile_text: str, job_text: str) -> float:
        if self._embedder is not None:
            vecs = list(self._embedder.embed([profile_text, job_text]))
            a, b = vecs[0], vecs[1]
            dot = float(sum(x * y for x, y in zip(a, b, strict=True)))
            norm_a = math.sqrt(float(sum(x * x for x in a)))
            norm_b = math.sqrt(float(sum(y * y for y in b)))
            return dot / (norm_a * norm_b) if norm_a and norm_b else 0.0
        return _token_cosine_similarity(profile_text, job_text)

    def assess(
        self, profile: CandidateProfile, opp: NormalizedOpportunity
    ) -> EligibilityAssessment:
        """Assess eligibility and compute a 0..100 match score with explicit reasons."""
        reasons: list[str] = []
        ineligible = False
        needs_llm = False

        # 1. Graduation year check (if explicitly stated)
        if opp.grad_eligibility and profile.graduation_year not in opp.grad_eligibility:
            ineligible = True
            reasons.append(
                f"Graduation year mismatch: requires {opp.grad_eligibility}, "
                f"candidate is {profile.graduation_year}."
            )
        elif opp.grad_eligibility:
            reasons.append(f"Graduation batch {profile.graduation_year} explicitly eligible.")

        # 2. Experience & fresher-friendly check
        title_lower = opp.title.lower()
        combined_text = f"{opp.title}\n{opp.description}"
        has_fresher_marker = bool(_FRESHER_MARKER_RE.search(combined_text))
        is_funding_lead = (
            opp.employment_type == "funding_lead"
            or "[funding lead]" in title_lower
            or opp.raw_metadata.get("kind") == "funding_lead"
        )
        is_senior_title = (
            bool(_SENIOR_TITLE_RE.search(opp.title))
            and not is_funding_lead
            and not any(kw in title_lower for kw in ("intern", "fresher", "graduate", "trainee"))
        )

        exp_match = re.match(r"(\d+)\s*(?:\+|-)", opp.experience_req)
        min_exp_years = int(exp_match.group(1)) if exp_match else None

        if profile.experience_years == 0:
            if is_senior_title:
                ineligible = True
                reasons.append(f"Role title '{opp.title}' targets experienced/senior candidates, not freshers.")
            elif min_exp_years is not None and min_exp_years >= 1 and not has_fresher_marker:
                ineligible = True
                reasons.append(
                    f"Experience requirement ({opp.experience_req}) does not accept 0-year freshers."
                )
            elif has_fresher_marker or "Fresher" in opp.experience_req:
                reasons.append("Explicitly accepts freshers / graduates / interns.")
        else:
            if min_exp_years is not None and min_exp_years > profile.experience_years:
                ineligible = True
                reasons.append(
                    f"Experience requirement ({opp.experience_req}) exceeds candidate's "
                    f"{profile.experience_years} yr(s) experience."
                )

        # 3. Required vs preferred skills (missing preferred never disqualifies)
        candidate_skills_lower = {s.lower() for s in profile.skills}
        matched_req = [s for s in opp.skills_required if s.lower() in candidate_skills_lower]
        missing_req = [s for s in opp.skills_required if s.lower() not in candidate_skills_lower]
        matched_pref = [s for s in opp.skills_preferred if s.lower() in candidate_skills_lower]

        if opp.skills_required:
            req_ratio = len(matched_req) / len(opp.skills_required)
            reasons.append(
                f"Matched {len(matched_req)}/{len(opp.skills_required)} required skills: "
                f"{', '.join(matched_req) or 'none'}."
            )
        else:
            req_ratio = 0.5
            reasons.append("No explicit required skills parsed; relying on semantic/role match.")

        if matched_pref:
            reasons.append(f"Matched preferred skills: {', '.join(matched_pref)}.")

        # 4. Role alignment & semantic similarity (AI prioritized, full CS + learn-on-job covered)
        role_match = any(
            any(tok in title_lower for tok in _tokenize(role) if len(tok) > 2)
            for role in profile.target_roles
        )
        is_ai_role = bool(_AI_ROLE_RE.search(opp.title))
        is_cs_role = bool(_CS_GENERAL_ROLE_RE.search(opp.title))
        is_learn_on_job = bool(_LEARN_ON_JOB_ROLE_RE.search(opp.title))

        if is_funding_lead:
            combined_low = f"{opp.title} {opp.description}".lower()
            is_tech_funding = any(
                kw in combined_low
                for kw in (
                    "ai", "llm", "genai", "ml", "machine learning", "saas", "software",
                    "developer", "devtools", "cloud", "data", "tech", "agent", "cyber",
                    "fintech", "automation", "analytics", "platform", "api", "robot", "startup",
                )
            )
            if not is_tech_funding:
                ineligible = True
                reasons.append("Funding news is outside the CS / AI / tech domain.")
            else:
                role_bonus = 22.0
                reasons.append("Newly funded CS/AI startup lead — explore & cold-email the team.")
        elif is_ai_role:
            role_bonus = 24.0
            reasons.append("Priority AI/ML/Data role match.")
        elif role_match or is_cs_role:
            role_bonus = 18.0
            reasons.append("Core CS/engineering role match.")
        elif is_learn_on_job:
            role_bonus = 12.0
            reasons.append("Java/Mobile role included under learn-on-the-job CS coverage.")
        else:
            role_bonus = 0.0
            ineligible = True
            reasons.append(f"Role '{opp.title}' is outside the CS / AI / software engineering domain.")

        # 5. Location eligibility: India (any mode) OR worldwide/APAC remote only
        loc_text = f"{opp.location} {opp.work_mode}".strip()
        is_india = bool(_INDIA_LOC_RE.search(loc_text))
        is_global_remote = bool(_GLOBAL_REMOTE_RE.search(loc_text))
        is_restricted = bool(_RESTRICTED_REGION_RE.search(loc_text))
        is_remote = "remote" in loc_text.lower() or opp.work_mode.lower() == "remote"

        if not is_india:
            if is_restricted and not is_global_remote:
                ineligible = True
                reasons.append(
                    f"Location '{opp.location}' is restricted outside India / not open to India-based remote."
                )
            elif opp.location.strip().lower() not in ("unspecified", "") and not (is_remote or is_global_remote):
                ineligible = True
                reasons.append(
                    f"Location '{opp.location}' is outside India and not listed as remote."
                )

        # 6. Reject unpaid internships / uncompensated roles
        if _UNPAID_RE.search(f"{opp.title}\n{opp.description}\n{opp.salary_info or ''}"):
            ineligible = True
            reasons.append("Excluded because listing appears to be unpaid / no stipend.")

        profile_summary = (
            f"{profile.degree} {profile.branch} {profile.graduation_year}. "
            f"Skills: {', '.join(profile.skills)}. "
            f"Roles: {', '.join(profile.target_roles)}."
        )
        sim = self._semantic_similarity(profile_summary, f"{opp.title}\n{opp.description[:1500]}")

        score = (req_ratio * 46.0) + (min(1.0, sim * 2.0) * 30.0) + role_bonus
        score = round(min(100.0, max(0.0, score)), 2)

        # Check for ambiguous conditions in JD
        ambiguous_markers = ("equivalent experience", "or related field", "depending on")
        if any(m in opp.description.lower() for m in ambiguous_markers) and 40.0 <= score <= 70.0:
            needs_llm = True

        if ineligible:
            status = EligibilityStatus.INELIGIBLE
        elif is_funding_lead or score >= 50.0 or (is_ai_role and req_ratio >= 0.3) or ((role_match or is_cs_role) and req_ratio >= 0.4):
            status = EligibilityStatus.ELIGIBLE
        elif is_learn_on_job:
            status = EligibilityStatus.ELIGIBLE if score >= 38.0 else EligibilityStatus.MAYBE
        else:
            status = EligibilityStatus.MAYBE

        return EligibilityAssessment(
            eligibility_status=status,
            match_score=score,
            matched_required_skills=matched_req,
            missing_required_skills=missing_req,
            matched_preferred_skills=matched_pref,
            reasons=reasons,
            needs_llm_clarification=needs_llm,
        )
