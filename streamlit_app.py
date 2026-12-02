"""TalentMatch AI - Streamlit front end.

This is a self-contained Streamlit app that runs the existing FastAPI backend
inside the same process (via FastAPI's TestClient). It reuses every backend
route, the SQLAlchemy models and the AI/RAG services - no separate API server
or Node/React build is required.

Run locally:
    streamlit run streamlit_app.py

Deploy:
    Point Streamlit Community Cloud at this repository with
    ``streamlit_app.py`` as the main file. Secrets (optional) can provide
    SECRET_KEY, DATABASE_URL and ANTHROPIC_API_KEY.
"""

import json
import os
import sys
from datetime import date, datetime, timezone
from pathlib import Path

import streamlit as st

BASE_DIR = Path(__file__).resolve().parent
BACKEND_DIR = BASE_DIR / "backend"

st.set_page_config(
    page_title="TalentMatch AI",
    page_icon="🤝",
    layout="wide",
    initial_sidebar_state="expanded",
)

# ---------------------------------------------------------------------------
# Configuration (must happen before importing the backend, which reads env at
# import time and creates the SQLAlchemy engine).
# ---------------------------------------------------------------------------


_SECRETS_AVAILABLE: bool | None = None


def _secrets_available() -> bool:
    """Load secrets only if a secrets.toml exists (avoids red error banners)."""
    global _SECRETS_AVAILABLE
    if _SECRETS_AVAILABLE is None:
        try:
            loader = getattr(st.secrets, "load_if_toml_exists", None)
            if callable(loader):
                _SECRETS_AVAILABLE = bool(loader())
            else:
                candidates = [
                    Path.home() / ".streamlit" / "secrets.toml",
                    BASE_DIR / ".streamlit" / "secrets.toml",
                ]
                _SECRETS_AVAILABLE = any(path.exists() for path in candidates)
        except Exception:
            _SECRETS_AVAILABLE = False
    return _SECRETS_AVAILABLE


def _secret(key: str, default: str = "") -> str:
    if not _secrets_available():
        return default
    try:
        value = st.secrets[key]
    except Exception:
        return default
    return str(value) if value is not None else default


def _configure_environment() -> None:
    # A root-level .env (if present) is respected by pydantic-settings; only
    # inject demo-friendly defaults when no .env exists (e.g. Streamlit Cloud).
    if not (BASE_DIR / ".env").exists():
        os.environ.setdefault(
            "DATABASE_URL", f"sqlite:///{(BASE_DIR / 'talentmatch.db').as_posix()}"
        )
        os.environ.setdefault("EMBEDDING_BACKEND", "hashing")
        os.environ.setdefault("UPLOAD_DIR", str(BASE_DIR / "uploads"))
        os.environ.setdefault("CHROMA_DIR", str(BASE_DIR / "chroma_data"))
        os.environ.setdefault("SECRET_KEY", "streamlit-dev-secret-change-me")
        os.environ.setdefault("ENVIRONMENT", "production")
        os.environ.setdefault("CORS_ORIGINS", "*")

    secret_key = _secret("SECRET_KEY")
    if secret_key:
        os.environ["SECRET_KEY"] = secret_key
    anthropic_key = _secret("ANTHROPIC_API_KEY")
    if anthropic_key:
        os.environ["ANTHROPIC_API_KEY"] = anthropic_key
    database_url = _secret("DATABASE_URL")
    if database_url:
        os.environ["DATABASE_URL"] = database_url

    (BASE_DIR / "uploads").mkdir(parents=True, exist_ok=True)
    (BASE_DIR / "chroma_data").mkdir(parents=True, exist_ok=True)


_configure_environment()

if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))


# ---------------------------------------------------------------------------
# Backend bootstrap
# ---------------------------------------------------------------------------


@st.cache_resource(show_spinner=False)
def get_client():
    """Initialise the DB, seed demo data once, and return an in-process client."""
    from sqlalchemy import func, select

    from app.database import Base, SessionLocal, engine, ensure_user_email_verification_columns
    from app.models import Course, User
    from app.services.course_advisor import ensure_course_index

    Base.metadata.create_all(bind=engine)
    ensure_user_email_verification_columns()

    with SessionLocal() as db:
        user_count = db.scalar(select(func.count()).select_from(User)) or 0
        course_count = db.scalar(select(func.count()).select_from(Course)) or 0

    if user_count == 0 or course_count == 0:
        from seed import load_seed_data

        load_seed_data()

    with SessionLocal() as db:
        ensure_course_index(db)

    from fastapi.testclient import TestClient

    from app.main import app

    return TestClient(app, raise_server_exceptions=False)


def _mark_email_verified(email: str) -> None:
    from sqlalchemy import select

    from app.database import SessionLocal
    from app.models import User

    with SessionLocal() as db:
        user = db.scalar(select(User).where(User.email == email.lower().strip()))
        if user is not None and not user.email_verified:
            user.email_verified = True
            user.email_verified_at = datetime.now(timezone.utc)
            db.commit()


def _smtp_configured() -> bool:
    try:
        from app.services.email import smtp_configured

        return bool(smtp_configured())
    except Exception:
        return False


# ---------------------------------------------------------------------------
# API helpers
# ---------------------------------------------------------------------------


def _error_text(response) -> str:
    try:
        payload = response.json()
    except Exception:
        return f"HTTP {response.status_code}: {response.text[:300]}"
    detail = payload.get("detail") if isinstance(payload, dict) else payload
    if isinstance(detail, dict):
        return str(detail.get("message") or detail.get("code") or detail)
    if isinstance(detail, list):
        messages = []
        for item in detail:
            if isinstance(item, dict):
                location = ".".join(str(part) for part in item.get("loc", []))
                messages.append(f"{location}: {item.get('msg', '')}".strip(": "))
            else:
                messages.append(str(item))
        return "; ".join(messages)
    return str(detail) if detail else f"HTTP {response.status_code}"


def _request(method: str, path: str, token: str | None = None, **kwargs):
    client = get_client()
    headers = dict(kwargs.pop("headers", {}) or {})
    if token:
        headers["Authorization"] = f"Bearer {token}"
    response = client.request(method, path, headers=headers, **kwargs)
    if response.status_code == 401 and token:
        st.session_state.token = None
        st.session_state.user = None
        st.session_state.pop("nav", None)
        st.warning("Your session expired. Please log in again.")
        st.rerun()
    return response


def api(method: str, path: str, **kwargs):
    return _request(method, path, token=st.session_state.get("token"), **kwargs)


def is_logged_in() -> bool:
    return bool(st.session_state.get("token"))


def user_role() -> str | None:
    user = st.session_state.get("user") or {}
    return user.get("role")


# ---------------------------------------------------------------------------
# Small UI helpers
# ---------------------------------------------------------------------------


def money(job: dict) -> str:
    low, high, currency = job.get("salary_min"), job.get("salary_max"), job.get("currency") or ""
    if low and high:
        return f"{currency} {low:,} - {high:,}"
    if low:
        return f"{currency} {low:,}+"
    if high:
        return f"Up to {currency} {high:,}"
    return "Salary not specified"


def skill_markdown(skills: list[str], color: str = "blue") -> str:
    if not skills:
        return "_none_"
    return " ".join(f":{color}-badge[{skill}]" for skill in skills)


def render_skills(label: str, skills: list[str], color: str = "blue") -> None:
    st.markdown(f"**{label}:** {skill_markdown(skills, color)}")


def render_course_card(course: dict, relevance: float | None = None) -> None:
    with st.container(border=True):
        title = course.get("title", "Course")
        st.markdown(f"#### {title}")
        st.caption(
            f"{course.get('provider', '')} · {course.get('level', '')} · {course.get('duration', '')}"
        )
        if relevance is not None:
            st.progress(min(max(relevance / 100.0, 0.0), 1.0), text=f"Relevance {relevance}%")
        covers = course.get("covers") or []
        if covers:
            render_skills("Covers your gaps", covers, "green")
        render_skills("Skills", course.get("skills") or [])
        st.write(course.get("description", ""))
        if course.get("url"):
            st.link_button("View course", course["url"])


def render_job_card(job: dict) -> None:
    with st.container(border=True):
        employer = job.get("employer") or {}
        st.markdown(f"#### {job.get('title', 'Job')}")
        st.caption(
            f"{employer.get('company_name', 'Company')} · "
            f"{job.get('location') or 'Location flexible'} · {job.get('job_type', '').replace('_', ' ').title()}"
        )
        st.write(money(job))
        render_skills("Required skills", job.get("required_skills") or [])
        with st.expander("View description"):
            st.write(job.get("description", ""))
            if job.get("deadline"):
                st.caption(f"Apply before {job['deadline']}")
            if employer.get("website"):
                st.caption(f"Website: {employer['website']}")


def render_advice(data: dict) -> None:
    gaps = data.get("skill_gaps") or []
    if gaps:
        render_skills("Skill gaps", gaps, "orange")
    st.info(data.get("advice", ""))
    st.caption(f"Generated by: {data.get('generated_by', 'fallback')}")
    courses = data.get("courses") or []
    if courses:
        for course in courses:
            render_course_card(course, relevance=course.get("relevance"))
    else:
        st.write("No catalog courses matched these gaps.")


def render_cv(cv: dict) -> None:
    st.markdown(f"**File:** {cv.get('filename')} ({cv.get('size_bytes', 0):,} bytes)")
    if cv.get("summary"):
        st.write(cv["summary"])
    render_skills("Skills", cv.get("skills") or [])
    titles = cv.get("job_titles") or []
    if titles:
        st.write("**Job titles:** " + ", ".join(titles))
    experience = cv.get("experience") or []
    if experience:
        st.write("**Experience**")
        for item in experience:
            st.write(
                f"- {item.get('title', '')} — {item.get('company', '')} "
                f"({item.get('start', '')} - {item.get('end', '')})"
            )
    education = cv.get("education") or []
    if education:
        st.write("**Education**")
        for item in education:
            st.write(f"- {item.get('degree', '')}, {item.get('institution', '')} ({item.get('year', '')})")


# ---------------------------------------------------------------------------
# Pages
# ---------------------------------------------------------------------------


def page_home() -> None:
    st.title("🤝 TalentMatch AI")
    st.subheader("AI-powered recruitment matching with explainable results")

    if is_logged_in():
        user = st.session_state.get("user") or {}
        st.success(f"Signed in as {user.get('full_name')} ({user.get('role', '').replace('_', ' ')}).")

    col1, col2, col3 = st.columns(3)
    with col1:
        st.markdown("#### For job seekers")
        st.write("Upload a CV, get ranked job matches with match %, skill gaps and grounds course plans.")
    with col2:
        st.markdown("#### For employers")
        st.write("Post roles, auto-extract required skills and review a ranked candidate pool.")
    with col3:
        st.markdown("#### Grounded AI / RAG")
        st.write("Explanations and course advice are restricted to real catalog courses. Fallbacks work offline.")

    st.divider()
    st.markdown("### How it works")
    st.markdown(
        "1. **Upload / parse a CV** (PDF or DOCX) — skills, titles, education and experience are extracted.\n"
        "2. **Hybrid matching** — 60% semantic similarity + 40% required-skill overlap.\n"
        "3. **Close the gaps** — RAG recommends catalog courses only; no invented courses.\n"
        "4. **Apply** — allowed only when the match score meets the configured minimum (default 50%)."
    )

    with st.expander("Demo accounts (password: Password123!)"):
        st.markdown(
            "- Job seeker: `alex@talentmatch.ai`\n"
            "- Job seeker: `priya@talentmatch.ai`\n"
            "- Employer: `employer+northstar@talentmatch.ai`\n"
            "- Employer: `employer+cobalt@talentmatch.ai`"
        )


def page_jobs() -> None:
    st.title("Public job board")
    st.caption("All open roles are visible without an account.")

    with st.form("job_filters"):
        c1, c2, c3 = st.columns([2, 1, 1])
        query = c1.text_input("Search", placeholder="Title, skill, company…")
        job_type = c2.selectbox(
            "Type", ["Any", "full_time", "part_time", "contract", "internship", "remote"]
        )
        location = c3.text_input("Location")
        submitted = st.form_submit_button("Search")

    params = {"limit": 50}
    if query:
        params["q"] = query
    if job_type != "Any":
        params["job_type"] = job_type
    if location:
        params["location"] = location

    response = api("GET", "/jobs", params=params)
    if response.status_code != 200:
        st.error(_error_text(response))
        return

    jobs = response.json()
    st.caption(f"{len(jobs)} open role(s)")
    if not jobs:
        st.info("No jobs match your filters.")
    for job in jobs:
        render_job_card(job)


def page_courses() -> None:
    st.title("Course catalog")
    c1, c2 = st.columns([3, 1])
    query = c1.text_input("Search courses", placeholder="Skill, provider, topic…")
    level = c2.selectbox("Level", ["Any", "beginner", "intermediate", "advanced"])

    params = {"limit": 100}
    if query:
        params["q"] = query
    if level != "Any":
        params["level"] = level

    response = api("GET", "/courses", params=params)
    if response.status_code != 200:
        st.error(_error_text(response))
        return

    courses = response.json()
    st.caption(f"{len(courses)} course(s)")
    if not courses:
        st.info("No courses match your filters.")
    for course in courses:
        render_course_card(course)


def page_login() -> None:
    st.title("Log in")
    with st.form("login_form"):
        email = st.text_input("Email")
        password = st.text_input("Password", type="password")
        submitted = st.form_submit_button("Log in", type="primary")

    if submitted:
        response = _request(
            "POST", "/auth/login", json={"email": email.strip(), "password": password}
        )
        if response.status_code == 200:
            data = response.json()
            st.session_state.token = data["access_token"]
            st.session_state.user = data["user"]
            st.session_state.pop("nav", None)
            st.success("Logged in.")
            st.rerun()
        elif response.status_code == 403:
            st.error(_error_text(response))
            st.caption("Use the Register tab if you still need to verify a new account.")
        else:
            st.error(_error_text(response))


def page_register() -> None:
    st.title("Create an account")

    if "reg_email" not in st.session_state:
        st.session_state.reg_email = ""

    with st.form("register_form"):
        role_label = st.selectbox("I am a…", ["Job seeker", "Employer"])
        full_name = st.text_input("Full name")
        email = st.text_input("Email")
        password = st.text_input("Password (min 8 characters)", type="password")
        company_name = ""
        if role_label == "Employer":
            company_name = st.text_input("Company name")
        submitted = st.form_submit_button("Create account", type="primary")

    if submitted:
        role = "employer" if role_label == "Employer" else "job_seeker"
        payload = {
            "full_name": full_name.strip(),
            "email": email.strip(),
            "password": password,
            "role": role,
        }
        if company_name.strip():
            payload["company_name"] = company_name.strip()

        response = _request("POST", "/auth/register", json=payload)
        if response.status_code != 201:
            st.error(_error_text(response))
        else:
            data = response.json()
            st.session_state.reg_email = email.strip().lower()
            if "access_token" in data:
                if not _smtp_configured():
                    _mark_email_verified(email)
                    me = _request(
                        "GET", "/auth/me", token=data["access_token"]
                    )
                    if me.status_code == 200:
                        data["user"] = me.json()
                st.session_state.token = data["access_token"]
                st.session_state.user = data["user"]
                st.session_state.pop("nav", None)
                st.session_state["nav"] = (
                    "My Profile & CV" if role == "job_seeker" else "My Jobs"
                )
                st.success("Account created and signed in.")
                st.rerun()
            else:
                st.info(data.get("message", "Verify your email to continue."))

    if st.session_state.reg_email and _smtp_configured():
        st.divider()
        st.subheader("Verify your email")
        with st.form("otp_form"):
            otp_email = st.text_input("Email", value=st.session_state.reg_email)
            code = st.text_input("6-digit code", max_chars=6)
            verify = st.form_submit_button("Verify code")
        if verify:
            response = _request(
                "POST",
                "/auth/verify-email-otp",
                json={"email": otp_email.strip(), "code": code.strip()},
            )
            if response.status_code == 200:
                st.success("Email verified. You can log in now.")
            else:
                st.error(_error_text(response))


def page_seeker_profile() -> None:
    st.title("My profile & CV")

    profile_response = api("GET", "/seeker/profile")
    if profile_response.status_code != 200:
        st.error(_error_text(profile_response))
        return
    profile = profile_response.json()

    render_skills("Effective skills", profile.get("skills") or [], "green")

    with st.form("profile_form"):
        st.subheader("Profile")
        full_name = st.text_input(
            "Full name", value=(st.session_state.get("user") or {}).get("full_name", "")
        )
        headline = st.text_input("Headline", value=profile.get("headline") or "")
        location = st.text_input("Location", value=profile.get("location") or "")
        phone = st.text_input("Phone", value=profile.get("phone") or "")
        bio = st.text_area("Bio", value=profile.get("bio") or "")
        manual_skills = st.text_input(
            "Additional skills (comma separated)",
            value=", ".join(profile.get("manual_skills") or []),
        )
        save = st.form_submit_button("Save profile", type="primary")

    if save:
        skills = [item.strip() for item in manual_skills.split(",") if item.strip()]
        payload = {
            "headline": headline,
            "location": location,
            "phone": phone,
            "bio": bio,
            "manual_skills": skills,
        }
        if full_name.strip():
            payload["full_name"] = full_name.strip()
        response = api("PUT", "/seeker/profile", json=payload)
        if response.status_code == 200:
            st.success("Profile updated.")
            st.rerun()
        else:
            st.error(_error_text(response))

    st.divider()
    st.subheader("Upload a CV")
    st.caption("PDF or DOCX, up to 5 MB. Uploading replaces your active CV.")
    upload = st.file_uploader("Choose a file", type=["pdf", "docx"])
    if st.button("Analyse CV", disabled=upload is None, type="primary"):
        response = api(
            "POST",
            "/seeker/cv",
            files={
                "file": (
                    upload.name,
                    upload.getvalue(),
                    upload.type or "application/octet-stream",
                )
            },
        )
        if response.status_code == 201:
            data = response.json()
            st.success(data.get("message", "CV analysed."))
            for point in data.get("key_points") or []:
                st.write(f"- {point}")
            st.rerun()
        else:
            st.error(_error_text(response))

    st.divider()
    st.subheader("Current CV")
    cv_response = api("GET", "/seeker/cv")
    if cv_response.status_code == 200:
        render_cv(cv_response.json())
    elif cv_response.status_code == 404:
        st.info("No CV uploaded yet.")
    else:
        st.error(_error_text(cv_response))


def page_recommended() -> None:
    st.title("Recommended jobs")

    response = api("GET", "/seeker/jobs/recommended", params={"limit": 15})
    if response.status_code != 200:
        if response.status_code == 400:
            st.info("Upload a CV on the **My Profile & CV** page to see personalised recommendations.")
        else:
            st.error(_error_text(response))
        return

    jobs = response.json()
    if not jobs:
        st.info("No recommendations yet.")
        return

    for job in jobs:
        with st.container(border=True):
            employer = job.get("employer") or {}
            st.markdown(f"#### {job.get('title')} — {job.get('score')}% match")
            st.caption(f"{employer.get('company_name', '')} · {job.get('location') or 'Flexible'}")
            st.progress(min(max(job.get("score", 0) / 100.0, 0.0), 1.0))
            st.write(job.get("explanation") or "")
            render_skills("Matched", job.get("matched_skills") or [], "green")
            render_skills("Missing", job.get("missing_skills") or [], "red")

            with st.expander("Apply / course plan"):
                note = st.text_area("Cover note (optional)", key=f"note_{job['id']}")
                if st.button("Apply now", key=f"apply_{job['id']}", type="primary"):
                    apply_response = api(
                        "POST",
                        f"/seeker/jobs/{job['id']}/apply",
                        json={"cover_note": note or None},
                    )
                    if apply_response.status_code == 201:
                        st.success("Application submitted.")
                    else:
                        st.error(_error_text(apply_response))

                if st.button("Courses to qualify", key=f"adv_{job['id']}"):
                    advice_response = api(
                        "GET",
                        "/seeker/courses/recommended",
                        params={"job_id": job["id"]},
                    )
                    if advice_response.status_code == 200:
                        st.session_state[f"advice_{job['id']}"] = advice_response.json()
                    else:
                        st.error(_error_text(advice_response))

                advice = st.session_state.get(f"advice_{job['id']}")
                if advice:
                    st.divider()
                    render_advice(advice)


def page_applications() -> None:
    st.title("My applications")
    response = api("GET", "/seeker/applications")
    if response.status_code != 200:
        st.error(_error_text(response))
        return
    applications = response.json()
    if not applications:
        st.info("You have not applied to any jobs yet.")
        return
    for application in applications:
        job = application.get("job") or {}
        with st.container(border=True):
            st.markdown(f"#### {job.get('title', 'Job')} — {application.get('match_score')}% match")
            st.caption(
                f"Status: {application.get('status', '')} · Applied {application.get('created_at', '')}"
            )
            if application.get("cover_note"):
                st.write(application["cover_note"])
            render_skills("Matched", application.get("matched_skills") or [], "green")
            render_skills("Missing", application.get("missing_skills") or [], "red")


def page_employer_profile() -> None:
    st.title("Company profile")
    response = api("GET", "/employer/profile")
    if response.status_code != 200:
        st.error(_error_text(response))
        return
    profile = response.json()

    with st.form("company_form"):
        company_name = st.text_input("Company name", value=profile.get("company_name") or "")
        website = st.text_input("Website", value=profile.get("website") or "")
        location = st.text_input("Location", value=profile.get("location") or "")
        description = st.text_area("Description", value=profile.get("description") or "")
        save = st.form_submit_button("Save company profile", type="primary")

    if save:
        payload = {
            "company_name": company_name,
            "website": website,
            "location": location,
            "description": description,
        }
        update = api("PUT", "/employer/profile", json=payload)
        if update.status_code == 200:
            st.success("Company profile updated.")
            st.rerun()
        else:
            st.error(_error_text(update))


def page_employer_jobs() -> None:
    st.title("My jobs")
    response = api("GET", "/employer/jobs")
    if response.status_code != 200:
        st.error(_error_text(response))
        return
    jobs = response.json()
    if not jobs:
        st.info("You have not posted any jobs yet.")
        return

    for job in jobs:
        with st.container(border=True):
            st.markdown(f"#### {job.get('title')}")
            st.caption(
                f"{job.get('status', '').title()} · {job.get('location') or 'Flexible'} · "
                f"{job.get('application_count', 0)} application(s)"
            )
            st.write(money(job))
            render_skills("Required skills", job.get("required_skills") or [])

            c1, c2, c3 = st.columns([1, 1, 2])
            if job.get("status") == "open":
                if c1.button("Close job", key=f"close_{job['id']}"):
                    patch = api("PATCH", f"/employer/jobs/{job['id']}", json={"status": "closed"})
                    if patch.status_code == 200:
                        st.rerun()
                    else:
                        st.error(_error_text(patch))
            else:
                if c1.button("Reopen job", key=f"open_{job['id']}"):
                    patch = api("PATCH", f"/employer/jobs/{job['id']}", json={"status": "open"})
                    if patch.status_code == 200:
                        st.rerun()
                    else:
                        st.error(_error_text(patch))

            confirm = c2.checkbox("Confirm", key=f"confirm_{job['id']}")
            if c3.button("Delete job", key=f"delete_{job['id']}", disabled=not confirm):
                delete = api("DELETE", f"/employer/jobs/{job['id']}")
                if delete.status_code in (200, 204):
                    st.rerun()
                else:
                    st.error(_error_text(delete))


def page_post_job() -> None:
    st.title("Post a job")
    st.caption("Required skills are auto-extracted from the description and merged with your input.")

    with st.form("post_job_form"):
        title = st.text_input("Job title")
        description = st.text_area("Description", height=180)
        required = st.text_input("Required skills (comma separated)")
        location = st.text_input("Location")
        job_type = st.selectbox(
            "Job type", ["full_time", "part_time", "contract", "internship", "remote"]
        )
        c1, c2, c3 = st.columns(3)
        salary_min = c1.number_input("Salary min", min_value=0, value=0, step=1000)
        salary_max = c2.number_input("Salary max", min_value=0, value=0, step=1000)
        currency = c3.text_input("Currency", value="USD")
        has_deadline = st.checkbox("Set an application deadline")
        deadline = st.date_input("Deadline", value=date.today()) if has_deadline else None
        publish = st.form_submit_button("Publish job", type="primary")

    if publish:
        skills = [item.strip() for item in required.split(",") if item.strip()]
        payload = {
            "title": title.strip(),
            "description": description.strip(),
            "required_skills": skills,
            "location": location.strip() or None,
            "job_type": job_type,
            "salary_min": int(salary_min) or None,
            "salary_max": int(salary_max) or None,
            "currency": currency.strip() or "USD",
            "deadline": deadline.isoformat() if deadline else None,
        }
        response = api("POST", "/employer/jobs", json=payload)
        if response.status_code == 201:
            data = response.json()
            st.success(f"Published '{data.get('title')}'.")
            render_skills("Detected required skills", data.get("required_skills") or [], "green")
        else:
            st.error(_error_text(response))


def page_candidates() -> None:
    st.title("Candidates")
    jobs_response = api("GET", "/employer/jobs")
    if jobs_response.status_code != 200:
        st.error(_error_text(jobs_response))
        return
    jobs = jobs_response.json()
    if not jobs:
        st.info("Post a job first to see candidates.")
        return

    labels = {f"{job['title']} ({job['status']})": job["id"] for job in jobs}
    selected_label = st.selectbox("Job", list(labels.keys()))
    job_id = labels[selected_label]
    status_filter = st.selectbox("Filter", ["all", "applied", "eligible"])

    response = api(
        "GET", f"/employer/jobs/{job_id}/candidates", params={"status": status_filter}
    )
    if response.status_code != 200:
        st.error(_error_text(response))
        return

    candidates = response.json()
    st.caption(f"{len(candidates)} candidate(s)")
    if not candidates:
        st.info("No candidates for this filter.")
        return

    for rank, candidate in enumerate(candidates, start=1):
        with st.container(border=True):
            badge = " ✅ Applied" if candidate.get("applied") else ""
            st.markdown(
                f"#### {rank}. {candidate.get('full_name')} — {candidate.get('score')}%{badge}"
            )
            st.caption(
                f"{candidate.get('headline') or 'Candidate'} · "
                f"{candidate.get('location') or 'Location not set'} · {candidate.get('email')}"
            )
            st.progress(min(max(candidate.get("score", 0) / 100.0, 0.0), 1.0))
            st.write(candidate.get("explanation") or "")
            render_skills("Matched", candidate.get("matched_skills") or [], "green")
            render_skills("Missing", candidate.get("missing_skills") or [], "red")
            if candidate.get("cv_filename"):
                st.caption(f"CV: {candidate['cv_filename']}")


def page_chat() -> None:
    st.title("Assistant")
    st.caption("Ask about jobs, skills or courses. Answers are grounded in your data and the catalog.")

    if "chat_history" not in st.session_state:
        st.session_state.chat_history = []

    for message in st.session_state.chat_history:
        with st.chat_message(message["role"]):
            st.write(message["content"])

    prompt = st.chat_input("Ask TalentMatch…")
    if not prompt:
        return

    history = st.session_state.chat_history[-10:]
    with st.chat_message("user"):
        st.write(prompt)

    response = api(
        "POST",
        "/api/chat",
        json={"message": prompt, "history": history},
    )
    if response.status_code != 200:
        st.error(_error_text(response))
        return

    answer_parts = []
    for line in response.text.splitlines():
        if not line.startswith("data:"):
            continue
        try:
            payload = json.loads(line[5:].strip())
        except json.JSONDecodeError:
            continue
        if isinstance(payload, dict) and payload.get("text"):
            answer_parts.append(payload["text"])
    answer = "".join(answer_parts) or "I could not generate an answer."

    with st.chat_message("assistant"):
        st.write(answer)

    st.session_state.chat_history.append({"role": "user", "content": prompt})
    st.session_state.chat_history.append({"role": "assistant", "content": answer})


# ---------------------------------------------------------------------------
# Navigation
# ---------------------------------------------------------------------------


def render_sidebar() -> str:
    st.sidebar.title("TalentMatch AI")

    if is_logged_in():
        user = st.session_state.get("user") or {}
        st.sidebar.success(f"{user.get('full_name')}\n\n{user.get('role', '').replace('_', ' ').title()}")
        role = user.get("role")
        pages = ["Home", "Job Board", "Courses"]
        if role == "job_seeker":
            pages += ["My Profile & CV", "Recommended Jobs", "My Applications"]
        elif role == "employer":
            pages += ["Company Profile", "My Jobs", "Post a Job", "Candidates"]
        pages += ["Assistant"]
        default_page = "Recommended Jobs" if role == "job_seeker" else "My Jobs"
    else:
        pages = ["Home", "Job Board", "Courses", "Login", "Register"]
        default_page = st.session_state.get("nav", "Home")

    if st.session_state.get("nav") not in pages:
        st.session_state["nav"] = default_page

    page = st.sidebar.radio("Navigate", pages, key="nav")

    st.sidebar.divider()
    if is_logged_in():
        if st.sidebar.button("Log out"):
            st.session_state.token = None
            st.session_state.user = None
            st.session_state.pop("nav", None)
            st.session_state.pop("chat_history", None)
            st.rerun()

    with st.sidebar.expander("System status"):
        try:
            health = _request("GET", "/health")
            if health.status_code == 200:
                data = health.json()
                st.write(f"API: {data.get('status')}")
                st.write(f"Embeddings: {data.get('embedding_backend')}")
                st.write(f"Vector store: {data.get('vector_store')}")
                st.write(f"AI (Claude): {'on' if data.get('ai_configured') else 'fallback'}")
        except Exception as exc:
            st.write(f"Unavailable: {exc}")

    return page


def main() -> None:
    if "token" not in st.session_state:
        st.session_state.token = None
    if "user" not in st.session_state:
        st.session_state.user = None

    with st.spinner("Starting TalentMatch…"):
        try:
            get_client()
        except Exception as exc:
            st.error("Could not start the backend.")
            st.exception(exc)
            st.stop()

    page = render_sidebar()

    routes = {
        "Home": page_home,
        "Job Board": page_jobs,
        "Courses": page_courses,
        "Login": page_login,
        "Register": page_register,
        "My Profile & CV": page_seeker_profile,
        "Recommended Jobs": page_recommended,
        "My Applications": page_applications,
        "Company Profile": page_employer_profile,
        "My Jobs": page_employer_jobs,
        "Post a Job": page_post_job,
        "Candidates": page_candidates,
        "Assistant": page_chat,
    }

    handler = routes.get(page)
    if handler is None:
        st.error("Unknown page.")
        return

    # Guard role-specific pages against direct navigation.
    seeker_pages = {"My Profile & CV", "Recommended Jobs", "My Applications"}
    employer_pages = {"Company Profile", "My Jobs", "Post a Job", "Candidates"}
    protected = {"Assistant"}
    if not is_logged_in() and (page in seeker_pages or page in employer_pages or page in protected):
        st.warning("Please log in to continue.")
        return
    if page in seeker_pages and user_role() != "job_seeker":
        st.warning("This page is for job seekers.")
        return
    if page in employer_pages and user_role() != "employer":
        st.warning("This page is for employers.")
        return

    handler()


if __name__ == "__main__":
    main()
else:
    main()
