"""Deterministic Python resume parser (PDF + plain text, zero LLM calls)."""

import re
from datetime import datetime, timezone
from io import BytesIO

from pypdf import PdfReader

from applications.jobscout.extraction.normalizer import DEFAULT_KNOWN_SKILLS
from applications.jobscout.models import CandidateProfile

_EXTRA_RESUME_SKILLS = [
    *DEFAULT_KNOWN_SKILLS,
    "Go",
    "Rust",
    "C",
    "C#",
    "Spring Boot",
    "Next.js",
    "Express",
    "MongoDB",
    "GraphQL",
    "Tailwind CSS",
    "PyTorch",
    "TensorFlow",
    "Scikit-learn",
    "Pandas",
    "NumPy",
    "OpenCV",
    "Linux",
    "CI/CD",
    "GitHub Actions",
    "GCP",
    "Azure",
]

_DEGREE_PATTERNS = (
    (r"\bB\.?\s*Tech\b|\bBachelor of Technology\b", "B.Tech"),
    (r"\bB\.?\s*E\.?\b|\bBachelor of Engineering\b", "B.E."),
    (r"\bM\.?\s*Tech\b|\bMaster of Technology\b", "M.Tech"),
    (r"\bMCA\b", "MCA"),
    (r"\bBCA\b", "BCA"),
    (r"\bB\.?\s*Sc\b", "B.Sc"),
)

_BRANCH_PATTERNS = (
    (r"\b(?:Computer Science|CSE|CS)\b", "CSE"),
    (r"\b(?:Information Technology|IT)\b", "IT"),
    (r"\b(?:Electronics|ECE)\b", "ECE"),
    (r"\b(?:Artificial Intelligence|AI\s*&\s*ML|AIML|Data Science)\b", "AI & Data Science"),
)


def extract_text_from_pdf_bytes(data: bytes) -> str:
    """Extract plain text from a PDF resume using pypdf."""
    reader = PdfReader(BytesIO(data))
    pages = [page.extract_text() or "" for page in reader.pages]
    return "\n".join(pages).strip()


def extract_contact_info_from_resume(text: str) -> dict[str, str]:
    """Deterministically extract email, phone, profile links, and CGPA from resume text."""
    info: dict[str, str] = {}
    email_m = re.search(r"[a-zA-Z0-9._%+\-]+@[a-zA-Z0-9.\-]+\.[a-zA-Z]{2,}", text or "")
    if email_m:
        info["email"] = email_m.group(0).strip()

    phone_m = re.search(r"(?:\+?\d{1,3}[\s\-]?)?(?:\(?\d{3,5}\)?[\s\-]?)?\d{3,5}[\s\-]?\d{4,5}", text or "")
    if phone_m:
        digits = re.sub(r"\D", "", phone_m.group(0))
        if 10 <= len(digits) <= 13:
            info["phone"] = phone_m.group(0).strip()

    li_m = re.search(r"(?:https?://)?(?:www\.)?linkedin\.com/in/[a-zA-Z0-9_\-%]+", text or "", re.IGNORECASE)
    if li_m:
        url = li_m.group(0).strip()
        info["linkedin_url"] = url if url.startswith("http") else f"https://{url}"

    gh_m = re.search(r"(?:https?://)?(?:www\.)?github\.com/[a-zA-Z0-9_\-]+", text or "", re.IGNORECASE)
    if gh_m:
        url = gh_m.group(0).strip()
        info["github_url"] = url if url.startswith("http") else f"https://{url}"

    cgpa_m = re.search(r"(?:CGPA|GPA)\s*[:\-]?\s*(\d(?:\.\d{1,2})?)", text or "", re.IGNORECASE)
    if cgpa_m:
        info["cgpa"] = cgpa_m.group(1)

    return info


def _infer_target_roles(skills: list[str], experience_years: int) -> list[str]:
    lower_skills = {s.lower() for s in skills}
    roles: list[str] = []
    if experience_years <= 1:
        roles.extend(
            [
                "Graduate Software Engineer",
                "Software Development Engineer",
                "Software Engineering Intern",
            ]
        )
    else:
        roles.append("Software Engineer")

    if lower_skills & {"python", "fastapi", "django", "flask", "postgresql", "rest apis", "go", "java"}:
        roles.append("Backend Developer")
    if "python" in lower_skills:
        roles.append("Python Developer")
    if lower_skills & {"react", "next.js", "javascript", "typescript"} and lower_skills & {
        "python",
        "node.js",
        "fastapi",
        "django",
        "postgresql",
    }:
        roles.append("Full-stack Developer")
    if lower_skills & {"langchain", "langgraph", "rag", "machine learning", "pytorch", "tensorflow", "computer vision"}:
        roles.extend(["AI Engineer", "ML Engineer"])
    if lower_skills & {"pandas", "numpy", "sql", "postgresql"}:
        roles.append("Data Engineer")
    return list(dict.fromkeys(roles))


def parse_resume_text(text: str, *, user_id: str = "local-default-user") -> CandidateProfile:
    """Deterministically extract skills, education, experience, and target roles from resume text."""
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    name = "Candidate"
    for line in lines[:5]:
        if "@" not in line and not re.search(r"\d{5,}", line) and len(line.split()) <= 5:
            name = line[:120]
            break

    # Degree & Branch
    degree = "B.Tech"
    for pat, label in _DEGREE_PATTERNS:
        if re.search(pat, text, re.IGNORECASE):
            degree = label
            break

    branch = "CSE"
    for pat, label in _BRANCH_PATTERNS:
        if re.search(pat, text, re.IGNORECASE):
            branch = label
            break

    # Graduation year (prefer latest year near graduation/batch/education, fallback to current+1)
    years = [int(y) for y in re.findall(r"\b(202[0-9]|2030)\b", text)]
    grad_year = max(years) if years else (datetime.now(timezone.utc).year + 1)

    # Experience years
    exp_years = 0
    exp_matches = [
        int(m)
        for m in re.findall(r"(\d+)\+?\s*(?:years?|yrs?)\s+(?:of\s+)?experience", text, re.IGNORECASE)
    ]
    if exp_matches:
        exp_years = max(exp_matches)

    # College line heuristic
    college = ""
    for line in lines:
        if re.search(r"\b(?:University|Institute|College|IIT|NIT|IIIT|MMMUT)\b", line, re.IGNORECASE):
            college = line[:200]
            break

    # Skills extraction
    lowered = text.lower()
    skills: list[str] = []
    for skill in dict.fromkeys(_EXTRA_RESUME_SKILLS):
        pat = re.compile(rf"(?<!\w){re.escape(skill.lower())}(?!\w)")
        if pat.search(lowered):
            skills.append(skill)

    target_roles = _infer_target_roles(skills, exp_years)

    # Extract projects section deterministically
    projects: list[dict[str, str]] = []
    in_projects = False
    for line in lines:
        low = line.lower().strip(": ")
        if low in {"projects", "academic projects", "personal projects", "key projects"}:
            in_projects = True
            continue
        if in_projects and low in {
            "experience",
            "work experience",
            "skills",
            "technical skills",
            "education",
            "certifications",
            "achievements",
        }:
            in_projects = False
            continue
        if in_projects and len(line) > 5:
            clean_proj = line.lstrip("•-* ").strip()
            if clean_proj:
                title_part, _, area_part = clean_proj.partition(" - ")
                projects.append(
                    {"name": title_part[:120], "area": area_part[:120] or "Project"}
                )
            if len(projects) >= 8:
                break

    # Detect preferred locations mentioned in resume, fallback to India/Remote defaults
    known_cities = ["Remote", "Bengaluru", "Bangalore", "Hyderabad", "Pune", "Delhi", "Noida", "Gurgaon", "Mumbai", "Chennai", "India"]
    found_locs = [c for c in known_cities if re.search(rf"\b{re.escape(c)}\b", text, re.IGNORECASE)]
    preferred_locations = list(
        dict.fromkeys([*found_locs, "Remote", "Bengaluru", "Hyderabad", "Pune", "Delhi NCR", "India"])
    )

    return CandidateProfile(
        user_id=user_id,
        name=name,
        college=college,
        degree=degree,
        branch=branch,
        graduation_year=grad_year,
        experience_years=exp_years,
        skills=skills,
        projects=projects,
        target_roles=target_roles,
        preferred_locations=preferred_locations,
    )
