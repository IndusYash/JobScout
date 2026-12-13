"""Initial configurable candidate profile (2027 CSE graduate, MMMUT Gorakhpur)."""

from applications.jobscout.models import CandidateProfile


def default_mmmut_2027_profile(user_id: str = "local-default-user") -> CandidateProfile:
    """Return the initial configurable candidate profile from Section 5.3."""
    return CandidateProfile(
        user_id=user_id,
        name="Candidate (MMMUT CSE 2027)",
        college="MMMUT, Gorakhpur",
        degree="B.Tech",
        branch="CSE",
        graduation_year=2027,
        skills=[
            "Python",
            "Java",
            "C++",
            "JavaScript",
            "HTML",
            "CSS",
            "FastAPI",
            "Backend Development",
            "PostgreSQL",
            "Docker",
            "LangChain",
            "LangGraph",
            "RAG",
            "Machine Learning",
            "Computer Vision",
            "REST APIs",
        ],
        projects=[
            {"name": "FinChat / Investo", "area": "AI / Financial Assistant"},
            {"name": "Autonomous AI Systems", "area": "Agentic Workflows"},
            {"name": "Photovoltaic Simulation Data Processing", "area": "Data Engineering / ML"},
            {"name": "Vehicle Analytics", "area": "Computer Vision"},
        ],
        target_roles=[
            "Graduate Software Engineer",
            "Software Development Engineer",
            "Backend Developer",
            "Python Developer",
            "Full-stack Developer",
            "AI Engineer",
            "AI Developer",
            "ML Engineer",
            "Data Engineer",
            "Software Engineering Intern",
            "Graduate Programme",
        ],
        preferred_locations=["Remote", "Bengaluru", "Hyderabad", "Pune", "Delhi NCR", "India"],
    )
