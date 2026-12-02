import { ArrowRight, Building2, CalendarDays, MapPin, Wallet } from "lucide-react";
import { useState } from "react";
import { Link } from "react-router-dom";
import { useAuth } from "../context/AuthContext";
import { classNames, formatDate, formatSalary, jobTypeLabel } from "../lib/utils";
import SkillTag, { SkillList } from "./SkillTag";

export default function PublicJobCard({ job }) {
  const { user } = useAuth();
  const [expanded, setExpanded] = useState(false);

  return (
    <article className="card flex h-full flex-col p-5">
      <div className="flex items-start justify-between gap-3">
        <div>
          <h3 className="text-base font-semibold leading-snug text-neutral-900">{job.title}</h3>
          <p className="mt-1 flex items-center gap-1.5 text-sm text-neutral-500">
            <Building2 size={14} /> {job.employer?.company_name || "Employer"}
          </p>
        </div>
        <SkillTag variant="matched">{jobTypeLabel(job.job_type)}</SkillTag>
      </div>

      <div className="mt-3 flex flex-wrap gap-x-4 gap-y-1.5 text-xs text-neutral-500">
        {job.location ? (
          <span className="inline-flex items-center gap-1">
            <MapPin size={13} /> {job.location}
          </span>
        ) : null}
        <span className="inline-flex items-center gap-1">
          <Wallet size={13} /> {formatSalary(job)}
        </span>
        <span className="inline-flex items-center gap-1">
          <CalendarDays size={13} /> {job.deadline ? `Apply by ${formatDate(job.deadline)}` : "Open until closed"}
        </span>
      </div>

      <div className="mt-4">
        <p className="mb-1.5 text-xs font-semibold uppercase tracking-wide text-neutral-500">
          Required skills
        </p>
        <SkillList skills={job.required_skills} variant="course" limit={8} />
      </div>

      <p
        className={classNames(
          "mt-3 flex-1 text-sm leading-relaxed text-neutral-600",
          expanded ? "" : "line-clamp-3",
        )}
      >
        {job.description}
      </p>
      <button
        type="button"
        className="mt-1 self-start text-xs font-semibold text-neutral-900 hover:underline"
        onClick={() => setExpanded((value) => !value)}
      >
        {expanded ? "Show less" : "Read more"}
      </button>

      {!user || user.role === "job_seeker" ? (
        <Link
          to={user ? "/seeker" : "/register?role=job_seeker"}
          className="mt-4 inline-flex items-center gap-1.5 text-sm font-semibold text-neutral-900 hover:underline"
        >
          {user ? "Open your matches to apply" : "Apply"} <ArrowRight size={14} />
        </Link>
      ) : null}
    </article>
  );
}
