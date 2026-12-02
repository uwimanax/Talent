from datetime import date

from fastapi import APIRouter, Depends, Query
from sqlalchemy import String, cast, or_, select
from sqlalchemy.orm import Session, selectinload

from ..database import get_db
from ..models import EmployerProfile, Job
from ..schemas import PublicJobOut

router = APIRouter(prefix="/jobs", tags=["Jobs"])


@router.get("", response_model=list[PublicJobOut])
def list_public_jobs(
    q: str | None = Query(default=None, max_length=120),
    job_type: str | None = Query(default=None, max_length=40),
    location: str | None = Query(default=None, max_length=160),
    limit: int = Query(default=50, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
    db: Session = Depends(get_db),
) -> list[Job]:
    query = (
        select(Job)
        .join(EmployerProfile, Job.employer_id == EmployerProfile.id)
        .options(selectinload(Job.employer))
        .where(Job.status == "open")
        .where((Job.deadline.is_(None)) | (Job.deadline >= date.today()))
    )
    if q:
        pattern = f"%{q.strip()}%"
        query = query.where(
            or_(
                Job.title.ilike(pattern),
                Job.description.ilike(pattern),
                Job.location.ilike(pattern),
                cast(Job.required_skills, String).ilike(pattern),
                EmployerProfile.company_name.ilike(pattern),
            )
        )
    if job_type:
        query = query.where(Job.job_type == job_type)
    if location:
        query = query.where(Job.location.ilike(f"%{location.strip()}%"))
    query = query.order_by(Job.created_at.desc(), Job.id.desc()).offset(offset).limit(limit)
    return list(db.scalars(query).all())
