"""Centralized authorization, privacy, date/time, and business policy rules."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
import re
from typing import Any, Iterable

IST = timezone(timedelta(hours=5, minutes=30))

VALID_ROLES = frozenset({"teen", "parent", "coach"})
VALID_ERROR_CODES = frozenset(
    {"forbidden", "not_found", "invalid_request", "needs_clarification"}
)

# Current FAQ policies (F017, 2026-09-01, supersedes F002; F016, 2026-11-15)
MIN_RESCHEDULE_NOTICE = timedelta(hours=12)
MAX_RESCHEDULES_PER_MONTH = 3


class ToolError(Exception):
    """Structured domain/validation error returned to tool callers."""

    def __init__(self, code: str, message: str) -> None:
        if code not in VALID_ERROR_CODES:
            raise ValueError(f"Unsupported error code: {code}")
        super().__init__(message)
        self.code = code
        self.message = message


@dataclass(frozen=True)
class CallerContext:
    """Authenticated caller identity and authorized student scope."""

    caller_id: str
    role: str
    authorized_student_ids: frozenset[str]


def normalize_id(raw: str) -> str:
    return raw.strip().upper()


def normalize_student_name(raw: str) -> str:
    collapsed = " ".join(raw.split())
    # Fix all-lowercase dirty entries (e.g. " aarav khanna") without mangling
    # mixed-case names like "Kiara D'Souza".
    if collapsed == collapsed.lower():
        return " ".join(part.capitalize() for part in collapsed.split(" "))
    return collapsed


def parse_iso_date(value: Any, field_name: str = "date") -> date:
    """Parse strict YYYY-MM-DD date arguments."""
    if not isinstance(value, str) or not re.fullmatch(r"\d{4}-\d{2}-\d{2}", value.strip()):
        raise ToolError(
            "invalid_request",
            f"'{field_name}' must be a valid date in YYYY-MM-DD format.",
        )
    try:
        return date.fromisoformat(value.strip())
    except ValueError as exc:
        raise ToolError(
            "invalid_request",
            f"'{field_name}' is not a valid calendar date: {value!r}.",
        ) from exc


def parse_progress_log_date(value: str) -> date:
    """Parse ISO YYYY-MM-DD or Indian DD/MM/YYYY dates found in progress_logs.json."""
    text = value.strip()
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}", text):
        return date.fromisoformat(text)
    if re.fullmatch(r"\d{2}/\d{2}/\d{4}", text):
        return datetime.strptime(text, "%d/%m/%Y").date()
    raise ValueError(f"Unrecognized log date format: {value!r}")


def parse_iso_datetime(value: Any, field_name: str = "new_datetime") -> datetime:
    """Parse an ISO-8601 datetime string (requiring a time component) into IST."""
    if not isinstance(value, str) or not value.strip():
        raise ToolError(
            "invalid_request",
            f"'{field_name}' must be a non-empty ISO-8601 datetime string.",
        )
    text = value.strip()
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}", text):
        raise ToolError(
            "needs_clarification",
            f"'{field_name}' includes a date without a time. Please specify the full time (e.g. '{text}T17:30:00+05:30').",
        )
    if not re.search(r"[T ]\d{2}:\d{2}", text):
        raise ToolError(
            "invalid_request",
            f"'{field_name}' must be an ISO-8601 datetime with time (e.g. '2026-12-28T17:30:00+05:30').",
        )
    normalized = text[:-1] + "+00:00" if text.endswith(("Z", "z")) else text
    try:
        dt = datetime.fromisoformat(normalized)
    except ValueError as exc:
        raise ToolError(
            "invalid_request",
            f"'{field_name}' is not a valid ISO-8601 datetime: {value!r}.",
        ) from exc
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=IST)
    return dt.astimezone(IST)


def is_winter_break(dt_ist: datetime) -> bool:
    """F016: No sessions from 30 December to 3 January (inclusive, IST)."""
    d = dt_ist.astimezone(IST).date()
    return (d.month == 12 and d.day >= 30) or (d.month == 1 and d.day <= 3)


def authenticate_caller(store: Any, caller_id: Any, role: Any) -> CallerContext:
    """Verify caller identity and derive the exact set of authorized students."""
    if not isinstance(role, str) or role.strip() not in VALID_ROLES:
        raise ToolError(
            "invalid_request",
            "Invalid or missing 'role'. Must be one of: teen, parent, coach.",
        )
    if not isinstance(caller_id, str) or not caller_id.strip():
        raise ToolError(
            "invalid_request",
            "Missing or invalid 'caller_id'.",
        )

    clean_role = role.strip()
    cid = normalize_id(caller_id)

    if clean_role == "teen":
        if cid not in store.students:
            raise ToolError("forbidden", f"Unknown or unauthorized teen caller '{caller_id}'.")
        return CallerContext(cid, clean_role, frozenset({cid}))

    if clean_role == "parent":
        parent = store.parents.get(cid)
        if parent is None:
            raise ToolError("forbidden", f"Unknown or unauthorized parent caller '{caller_id}'.")
        valid_students = frozenset(
            sid for sid in parent["student_ids"] if sid in store.students
        )
        return CallerContext(cid, clean_role, valid_students)

    coach = store.coaches.get(cid)
    if coach is None:
        raise ToolError("forbidden", f"Unknown or unauthorized coach caller '{caller_id}'.")
    valid_students = frozenset(
        sid for sid, st in store.students.items() if st["coach_id"] == cid
    )
    return CallerContext(cid, clean_role, valid_students)


def resolve_authorized_student(
    store: Any, caller: CallerContext, student_id_arg: Any
) -> dict[str, Any]:
    """Resolve and authorize access to a single student record."""
    if student_id_arg is None or (isinstance(student_id_arg, str) and not student_id_arg.strip()):
        if len(caller.authorized_student_ids) > 1:
            options = ", ".join(
                f"{sid} ({store.students[sid]['name']})"
                for sid in sorted(caller.authorized_student_ids)
            )
            raise ToolError(
                "needs_clarification",
                f"Multiple students are accessible ({options}). Please specify 'student_id'.",
            )
        raise ToolError("invalid_request", "Missing required argument: 'student_id'.")

    if not isinstance(student_id_arg, str):
        raise ToolError("invalid_request", "'student_id' must be a string.")

    raw = student_id_arg.strip()
    sid = normalize_id(raw)

    if sid in store.students:
        if sid not in caller.authorized_student_ids:
            raise ToolError(
                "forbidden",
                f"Caller '{caller.caller_id}' ({caller.role}) is not authorized to access student '{sid}'.",
            )
        return store.students[sid]

    # Check if caller passed a student name instead of a student_id
    query = raw.lower()
    matching = [
        store.students[auth_sid]
        for auth_sid in sorted(caller.authorized_student_ids)
        if query in store.students[auth_sid]["name"].lower()
    ]
    if len(matching) > 1:
        options = ", ".join(f"{s['student_id']} ({s['name']})" for s in matching)
        raise ToolError(
            "needs_clarification",
            f"Multiple students match '{raw}': {options}. Please provide the exact 'student_id'.",
        )
    if len(matching) == 1:
        s = matching[0]
        raise ToolError(
            "needs_clarification",
            f"Please pass 'student_id' ('{s['student_id']}' for {s['name']}) rather than a name.",
        )

    raise ToolError("not_found", f"Student '{raw}' not found.")


def ensure_session_access(caller: CallerContext, session: dict[str, Any]) -> None:
    if session["student_id"] not in caller.authorized_student_ids:
        raise ToolError(
            "forbidden",
            f"Caller '{caller.caller_id}' ({caller.role}) is not authorized to access session '{session['session_id']}'.",
        )


def validate_reschedule(
    store: Any,
    caller: CallerContext,
    session: dict[str, Any],
    new_dt_ist: datetime,
) -> None:
    """Enforce all authorization, state, notice, break, cap, and conflict rules."""
    ensure_session_access(caller, session)

    now = store.now
    sid = session["student_id"]

    if session["status"] == "cancelled":
        raise ToolError(
            "invalid_request",
            f"Session '{session['session_id']}' is cancelled and cannot be rescheduled.",
        )
    if session["status"] == "completed":
        raise ToolError(
            "invalid_request",
            f"Session '{session['session_id']}' is already completed and cannot be rescheduled.",
        )
    if session["status"] != "scheduled":
        raise ToolError(
            "invalid_request",
            f"Session '{session['session_id']}' has status '{session['status']}' and cannot be rescheduled.",
        )

    current_start: datetime = session["start_dt"]
    if current_start <= now:
        raise ToolError(
            "invalid_request",
            f"Session '{session['session_id']}' ({current_start.isoformat()}) is already in the past and cannot be rescheduled.",
        )

    if current_start - now < MIN_RESCHEDULE_NOTICE:
        hours_left = (current_start - now).total_seconds() / 3600
        raise ToolError(
            "invalid_request",
            f"Rescheduling requires at least 12 hours' notice; session '{session['session_id']}' starts in {hours_left:.1f} hours.",
        )

    if new_dt_ist <= now:
        raise ToolError(
            "invalid_request",
            "Cannot reschedule a session to a time in the past.",
        )

    if new_dt_ist - now < MIN_RESCHEDULE_NOTICE:
        raise ToolError(
            "invalid_request",
            "New session time must be at least 12 hours from the current time.",
        )

    if new_dt_ist == current_start:
        raise ToolError(
            "invalid_request",
            "New datetime is identical to the session's current start time.",
        )

    if is_winter_break(new_dt_ist):
        raise ToolError(
            "invalid_request",
            "Sessions cannot be scheduled during the winter break (30 December to 3 January).",
        )

    month_key = (sid, now.year, now.month)
    used = store.reschedule_counts.get(month_key, 0)
    if used >= MAX_RESCHEDULES_PER_MONTH:
        raise ToolError(
            "invalid_request",
            f"Student '{sid}' has reached the maximum of {MAX_RESCHEDULES_PER_MONTH} rescheduled sessions this month.",
        )

    # Double-booking checks (student and mentor) against active upcoming sessions
    new_end = new_dt_ist + timedelta(minutes=session["duration_min"])
    for other in store.sessions.values():
        if other["session_id"] == session["session_id"]:
            continue
        if other["status"] != "scheduled" or other["start_dt"] <= now:
            continue
        other_start = other["start_dt"]
        other_end = other_start + timedelta(minutes=other["duration_min"])
        overlaps = new_dt_ist < other_end and other_start < new_end
        if not overlaps:
            continue
        if other["student_id"] == sid:
            raise ToolError(
                "invalid_request",
                f"Student '{sid}' already has session '{other['session_id']}' scheduled at {other_start.isoformat()}.",
            )
        if other["mentor_id"] == session["mentor_id"]:
            raise ToolError(
                "invalid_request",
                f"Mentor '{session['mentor_name']}' already has another session scheduled at {other_start.isoformat()}.",
            )


def project_student(student: dict[str, Any]) -> dict[str, Any]:
    """Return non-PII student summary matching sample_calls.json."""
    return {
        "student_id": student["student_id"],
        "name": student["name"],
        "grade": student["grade"],
        "coach_id": student["coach_id"],
        "status": student["status"],
    }


def project_session(session: dict[str, Any], role: str) -> dict[str, Any]:
    """Project a session safely: NEVER expose internal_note to teens or parents."""
    data: dict[str, Any] = {
        "session_id": session["session_id"],
        "student_id": session["student_id"],
        "type": session["type"],
        "mentor_name": session["mentor_name"],
        "start": session["start_dt"].isoformat(),
        "duration_min": session["duration_min"],
        "status": session["status"],
        "summary": session["summary_for_family"] or None,
    }
    if role == "coach":
        data["internal_note"] = session["internal_note"] or None
    return data


def project_progress_entry(entry: dict[str, Any]) -> dict[str, Any]:
    return {
        "log_id": entry["log_id"],
        "student_id": entry["student_id"],
        "date": entry["date_obj"].isoformat(),
        "text": entry["text"],
    }


def filter_faqs_for_role(faqs: Iterable[dict[str, Any]], role: str) -> list[dict[str, Any]]:
    """Only coaches may access internal-audience FAQs."""
    if role == "coach":
        return list(faqs)
    return [f for f in faqs if f.get("audience", "all") == "all"]


def project_faq(faq: dict[str, Any]) -> dict[str, Any]:
    return {
        "faq_id": faq["faq_id"],
        "question": faq["question"],
        "answer": faq["answer"],
        "updated_at": faq["updated_at"],
    }
