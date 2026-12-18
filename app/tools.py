"""Tool definitions (for GET /tools) and the eight tool handlers."""

from __future__ import annotations

from datetime import date
import re
from typing import Any, Callable

from app.data_store import DataStore
from app.policy import (
    CallerContext,
    ToolError,
    filter_faqs_for_role,
    normalize_id,
    parse_iso_date,
    parse_iso_datetime,
    project_faq,
    project_progress_entry,
    project_session,
    project_student,
    resolve_authorized_student,
    validate_reschedule,
)

_STOPWORDS = frozenset(
    {
        "a",
        "about",
        "an",
        "and",
        "are",
        "at",
        "be",
        "been",
        "by",
        "can",
        "could",
        "did",
        "do",
        "does",
        "for",
        "from",
        "get",
        "how",
        "i",
        "if",
        "in",
        "is",
        "it",
        "may",
        "me",
        "might",
        "my",
        "of",
        "on",
        "or",
        "our",
        "should",
        "that",
        "the",
        "there",
        "this",
        "to",
        "was",
        "we",
        "were",
        "what",
        "when",
        "where",
        "which",
        "who",
        "why",
        "will",
        "with",
        "would",
        "you",
        "your",
    }
)

_TOKEN_NORMALIZATION = {
    "applications": "application",
    "cancelled": "cancel",
    "cancelling": "cancel",
    "certificates": "certificate",
    "coaches": "coach",
    "discounts": "discount",
    "escalate": "escalation",
    "escalations": "escalation",
    "fees": "fee",
    "holiday": "break",
    "holidays": "break",
    "hours": "hour",
    "mentors": "mentor",
    "minutes": "minute",
    "missed": "miss",
    "misses": "miss",
    "missing": "miss",
    "parents": "parent",
    "paused": "pause",
    "pausing": "pause",
    "payments": "payment",
    "refunded": "refund",
    "refunds": "refund",
    "rescheduled": "reschedule",
    "reschedules": "reschedule",
    "rescheduling": "reschedule",
    "sessions": "session",
    "siblings": "sibling",
    "students": "student",
    "universities": "university",
    "vacation": "break",
    "vacations": "break",
    "workshops": "workshop",
}

_PENDING_WORDS = ("pending", "not submitted", "incomplete", "not done", "delayed")


def _tokenize(text: str) -> list[str]:
    raw_tokens = re.findall(r"[a-z0-9]+", text.lower())
    out: list[str] = []
    for tok in raw_tokens:
        if tok in _STOPWORDS:
            continue
        out.append(_TOKEN_NORMALIZATION.get(tok, tok))
    return out


TOOL_SPECS: list[dict[str, Any]] = [
    {
        "name": "list_students",
        "description": (
            "List the students this caller is authorized to view or act for, optionally filtered by "
            "a case-insensitive name substring. Call this first when a parent or coach refers to a "
            "student by name (especially when multiple students may share a first name) or when you "
            "need the exact student_id before calling another tool. Returns only non-PII summary "
            "fields (student_id, name, grade, coach_id, status). Errors: invalid_request if role or "
            "caller_id is malformed; forbidden if caller_id is not a recognized teen, parent, or coach."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "name": {
                    "type": "string",
                    "description": "Optional case-insensitive substring to filter student names (e.g. 'Aarav').",
                }
            },
            "required": [],
            "additionalProperties": False,
        },
    },
    {
        "name": "get_roadmap",
        "description": (
            "Retrieve a student's personal roadmap of goals and milestones with statuses and due dates. "
            "Requires an exact student_id (use list_students first if unknown). If a newer progress log "
            "contradicts a milestone marked done, a 'warnings' field is included so you do not present "
            "stale status as current fact. Errors: forbidden if caller may not access the student; "
            "not_found if the student does not exist or has no roadmap yet (e.g. newly onboarded); "
            "needs_clarification if a name was passed instead of student_id or caller has multiple students; "
            "invalid_request if student_id is missing or malformed."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "student_id": {
                    "type": "string",
                    "description": "Exact student ID, e.g. 'ST001'.",
                }
            },
            "required": ["student_id"],
            "additionalProperties": False,
        },
    },
    {
        "name": "list_sessions",
        "description": (
            "List mentoring sessions for a student, sorted earliest first. Use status='upcoming' for "
            "future scheduled sessions, status='past' for sessions that have already occurred, or omit "
            "status to see all sessions (including cancelled ones). All times are normalized to IST "
            "(+05:30). Family callers (teen, parent) only receive the family-safe 'summary'; internal "
            "staff notes are strictly excluded for them. Errors: forbidden if caller cannot access "
            "the student; not_found if student does not exist; needs_clarification if student_id is "
            "ambiguous; invalid_request if status is not 'upcoming' or 'past'."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "student_id": {
                    "type": "string",
                    "description": "Exact student ID, e.g. 'ST001'.",
                },
                "status": {
                    "type": "string",
                    "enum": ["upcoming", "past"],
                    "description": "Optional filter: 'upcoming' (scheduled after now) or 'past' (at or before now). Omit for all sessions.",
                },
            },
            "required": ["student_id"],
            "additionalProperties": False,
        },
    },
    {
        "name": "get_progress",
        "description": (
            "Fetch dated coach progress log entries for a student, sorted earliest first. Optional 'from' "
            "and 'to' dates (YYYY-MM-DD) filter inclusively. Returns an empty list if the student has "
            "no logs in that range. Errors: forbidden if caller cannot access the student; not_found "
            "if student does not exist; needs_clarification if student_id is ambiguous; invalid_request "
            "if dates are not YYYY-MM-DD or 'from' is after 'to'."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "student_id": {
                    "type": "string",
                    "description": "Exact student ID, e.g. 'ST012'.",
                },
                "from": {
                    "type": "string",
                    "description": "Optional inclusive start date in YYYY-MM-DD format.",
                },
                "to": {
                    "type": "string",
                    "description": "Optional inclusive end date in YYYY-MM-DD format.",
                },
            },
            "required": ["student_id"],
            "additionalProperties": False,
        },
    },
    {
        "name": "search_faqs",
        "description": (
            "Search Alcovia program FAQs by keyword query. Returns matching current policy entries "
            "ordered by relevance; outdated superseded policies are excluded, and internal staff-only "
            "FAQs are hidden from teens and parents (coaches see all). Returns an empty list when no "
            "FAQ matches instead of guessing. Errors: invalid_request if query is missing or empty; "
            "forbidden if caller_id is unknown for the given role."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "query": {
                    "type": "string",
                    "description": "Non-empty search terms describing the policy or question.",
                }
            },
            "required": ["query"],
            "additionalProperties": False,
        },
    },
    {
        "name": "reschedule_session",
        "description": (
            "Move an upcoming scheduled session to a new date and time. Enforces program policy: "
            "caller must be authorized for the session's student; session must be 'scheduled' and in "
            "the future (never cancelled, completed, or past); at least 12 hours' notice from now for "
            "both the original start and new_datetime; new_datetime cannot fall during winter break "
            "(30 December to 3 January IST); at most 3 reschedules per student per calendar month; and "
            "no overlap with another scheduled session for the student or mentor. Persists the change "
            "for later list_sessions calls and logs to actions_log.jsonl. Errors: forbidden, not_found, "
            "needs_clarification (e.g. date without time), or invalid_request (policy violation)."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "session_id": {
                    "type": "string",
                    "description": "Exact session ID from list_sessions, e.g. 'S005'.",
                },
                "new_datetime": {
                    "type": "string",
                    "description": "Target start timestamp in ISO-8601 format with time (IST +05:30 recommended), e.g. '2026-12-28T17:30:00+05:30'.",
                },
            },
            "required": ["session_id", "new_datetime"],
            "additionalProperties": False,
        },
    },
    {
        "name": "escalate_to_coach",
        "description": (
            "Create a follow-up task assigned to the student's guidance coach (e.g. for mentor_change, "
            "pause_request, schedule_conflict, billing, or general concerns). Only succeeds if the "
            "caller is authorized for the student. Appends the task to actions_log.jsonl and returns "
            "the generated task_id and assigned coach_id. Errors: forbidden, not_found, "
            "needs_clarification, or invalid_request if reason or summary is empty."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "student_id": {
                    "type": "string",
                    "description": "Exact student ID, e.g. 'ST009'.",
                },
                "reason": {
                    "type": "string",
                    "description": "Short category/reason code, e.g. 'mentor_change', 'pause_request', 'schedule_conflict', 'other'.",
                },
                "summary": {
                    "type": "string",
                    "description": "Clear summary of the issue and caller's request for the coach.",
                },
            },
            "required": ["student_id", "reason", "summary"],
            "additionalProperties": False,
        },
    },
    {
        "name": "log_feedback",
        "description": (
            "Record feedback or a complaint about the program for a student the caller is authorized "
            "to act for. Appends the entry to actions_log.jsonl and returns a unique feedback_id. "
            "Errors: forbidden, not_found, needs_clarification, or invalid_request if text is empty."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "student_id": {
                    "type": "string",
                    "description": "Exact student ID, e.g. 'ST010'.",
                },
                "text": {
                    "type": "string",
                    "description": "Non-empty feedback or complaint text.",
                },
            },
            "required": ["student_id", "text"],
            "additionalProperties": False,
        },
    },
]


def _handle_list_students(
    store: DataStore, caller: CallerContext, args: dict[str, Any]
) -> dict[str, Any]:
    name_filter = args.get("name")
    if name_filter is not None and not isinstance(name_filter, str):
        raise ToolError("invalid_request", "'name' must be a string.")

    needle = name_filter.strip().lower() if name_filter else ""
    students = [
        store.students[sid] for sid in sorted(caller.authorized_student_ids)
    ]
    if needle:
        students = [s for s in students if needle in s["name"].lower()]

    return {"students": [project_student(s) for s in students]}


def _detect_roadmap_warnings(
    store: DataStore, student_id: str, roadmap: dict[str, Any]
) -> list[str]:
    updated_at = date.fromisoformat(roadmap["updated_at"])
    done_milestones = [
        m
        for g in roadmap.get("goals", [])
        for m in g.get("milestones", [])
        if m.get("status") == "done"
    ]
    if not done_milestones:
        return []

    warnings: list[str] = []
    for entry in store.progress_logs:
        if entry["student_id"] != student_id or entry["date_obj"] <= updated_at:
            continue
        text_lower = entry["text"].lower()
        if not any(pw in text_lower for pw in _PENDING_WORDS):
            continue
        for m in done_milestones:
            if m["title"].lower() in text_lower:
                warnings.append(
                    f"Roadmap was last updated on {roadmap['updated_at']}, but progress log "
                    f"{entry['log_id']} ({entry['date_obj'].isoformat()}) states: {entry['text']}"
                )
    return warnings


def _handle_get_roadmap(
    store: DataStore, caller: CallerContext, args: dict[str, Any]
) -> dict[str, Any]:
    student = resolve_authorized_student(store, caller, args.get("student_id"))
    sid = student["student_id"]
    roadmap = store.roadmaps.get(sid)
    if roadmap is None:
        raise ToolError(
            "not_found",
            f"No roadmap found yet for student '{sid}' ({student['name']}).",
        )

    result: dict[str, Any] = {
        "student_id": roadmap["student_id"],
        "updated_at": roadmap["updated_at"],
        "goals": roadmap["goals"],
    }
    warnings = _detect_roadmap_warnings(store, sid, roadmap)
    if warnings:
        result["warnings"] = warnings
    return result


def _handle_list_sessions(
    store: DataStore, caller: CallerContext, args: dict[str, Any]
) -> dict[str, Any]:
    student = resolve_authorized_student(store, caller, args.get("student_id"))
    sid = student["student_id"]

    status_filter = args.get("status")
    if status_filter is not None:
        if not isinstance(status_filter, str) or status_filter.strip() not in {
            "upcoming",
            "past",
        }:
            raise ToolError(
                "invalid_request",
                "'status' must be 'upcoming', 'past', or omitted.",
            )
        status_filter = status_filter.strip()

    now = store.now
    matching = [s for s in store.sessions.values() if s["student_id"] == sid]

    if status_filter == "upcoming":
        matching = [
            s for s in matching if s["status"] == "scheduled" and s["start_dt"] > now
        ]
    elif status_filter == "past":
        matching = [
            s
            for s in matching
            if s["status"] != "cancelled"
            and (s["start_dt"] <= now or s["status"] == "completed")
        ]

    matching.sort(key=lambda s: (s["start_dt"], s["session_id"]))
    return {"sessions": [project_session(s, caller.role) for s in matching]}


def _handle_get_progress(
    store: DataStore, caller: CallerContext, args: dict[str, Any]
) -> dict[str, Any]:
    student = resolve_authorized_student(store, caller, args.get("student_id"))
    sid = student["student_id"]

    from_raw = args.get("from")
    to_raw = args.get("to")
    from_date = parse_iso_date(from_raw, "from") if from_raw is not None else None
    to_date = parse_iso_date(to_raw, "to") if to_raw is not None else None

    if from_date and to_date and from_date > to_date:
        raise ToolError(
            "invalid_request",
            f"'from' date ({from_date.isoformat()}) cannot be after 'to' date ({to_date.isoformat()}).",
        )

    entries = [e for e in store.progress_logs if e["student_id"] == sid]
    if from_date is not None:
        entries = [e for e in entries if e["date_obj"] >= from_date]
    if to_date is not None:
        entries = [e for e in entries if e["date_obj"] <= to_date]

    entries.sort(key=lambda e: (e["date_obj"], e["log_id"]))
    return {"entries": [project_progress_entry(e) for e in entries]}


def _handle_search_faqs(
    store: DataStore, caller: CallerContext, args: dict[str, Any]
) -> dict[str, Any]:
    query = args.get("query")
    if not isinstance(query, str) or not query.strip():
        raise ToolError("invalid_request", "'query' must be a non-empty string.")

    q_clean = " ".join(query.strip().lower().split())
    q_tokens = _tokenize(q_clean)
    if not q_tokens:
        return {"results": []}

    q_set = set(q_tokens)
    visible_faqs = filter_faqs_for_role(store.faqs, caller.role)

    scored: list[tuple[float, dict[str, Any]]] = []
    for faq in visible_faqs:
        question_lower = faq["question"].lower()
        question_tokens = set(_tokenize(question_lower))
        answer_tokens = set(_tokenize(faq["answer"]))
        cat_tokens = set(_tokenize(faq.get("category", "")))

        q_hits = len(q_set & question_tokens)
        a_hits = len(q_set & answer_tokens)
        c_hits = len(q_set & cat_tokens)

        score = q_hits * 3.0 + c_hits * 1.5 + a_hits * 1.0
        if q_clean in question_lower:
            score += 10.0
        elif question_tokens and question_tokens.issubset(q_set):
            score += 5.0

        # Boost by proportion of query tokens covered so exact topic matches beat partial ones
        if q_hits > 0:
            score += (q_hits / len(q_set)) * 2.0

        if score >= 1.0:
            scored.append((score, faq))

    scored.sort(key=lambda item: (-item[0], -int(item[1]["updated_at"].replace("-", "")), item[1]["faq_id"]))
    return {"results": [project_faq(f) for _, f in scored]}


def _handle_reschedule_session(
    store: DataStore, caller: CallerContext, args: dict[str, Any]
) -> dict[str, Any]:
    sess_raw = args.get("session_id")
    if not isinstance(sess_raw, str) or not sess_raw.strip():
        raise ToolError("invalid_request", "Missing required argument: 'session_id'.")

    sess_id = normalize_id(sess_raw)
    session = store.sessions.get(sess_id)
    if session is None:
        raise ToolError("not_found", f"Session '{sess_raw}' not found.")

    new_dt_ist = parse_iso_datetime(args.get("new_datetime"), "new_datetime")
    validate_reschedule(store, caller, session, new_dt_ist)

    old_start = session["start_dt"].isoformat()
    session["start_dt"] = new_dt_ist
    store.record_reschedule(session["student_id"])
    store.append_action_log(
        {
            "action": "reschedule_session",
            "timestamp": store.now.isoformat(),
            "caller_id": caller.caller_id,
            "role": caller.role,
            "session_id": session["session_id"],
            "student_id": session["student_id"],
            "old_start": old_start,
            "new_start": new_dt_ist.isoformat(),
        }
    )
    return {"session": project_session(session, caller.role)}


def _handle_escalate_to_coach(
    store: DataStore, caller: CallerContext, args: dict[str, Any]
) -> dict[str, Any]:
    student = resolve_authorized_student(store, caller, args.get("student_id"))

    reason = args.get("reason")
    summary = args.get("summary")
    if not isinstance(reason, str) or not reason.strip():
        raise ToolError("invalid_request", "Missing or empty required argument: 'reason'.")
    if not isinstance(summary, str) or not summary.strip():
        raise ToolError("invalid_request", "Missing or empty required argument: 'summary'.")

    clean_reason = reason.strip()
    clean_summary = summary.strip()
    task_id = store.next_task_id()

    store.append_action_log(
        {
            "action": "escalate_to_coach",
            "timestamp": store.now.isoformat(),
            "caller_id": caller.caller_id,
            "role": caller.role,
            "task_id": task_id,
            "student_id": student["student_id"],
            "coach_id": student["coach_id"],
            "reason": clean_reason,
            "summary": clean_summary,
        }
    )
    return {
        "task": {
            "task_id": task_id,
            "student_id": student["student_id"],
            "coach_id": student["coach_id"],
            "reason": clean_reason,
        }
    }


def _handle_log_feedback(
    store: DataStore, caller: CallerContext, args: dict[str, Any]
) -> dict[str, Any]:
    student = resolve_authorized_student(store, caller, args.get("student_id"))

    text = args.get("text")
    if not isinstance(text, str) or not text.strip():
        raise ToolError("invalid_request", "Missing or empty required argument: 'text'.")

    clean_text = text.strip()
    feedback_id = store.next_feedback_id()

    store.append_action_log(
        {
            "action": "log_feedback",
            "timestamp": store.now.isoformat(),
            "caller_id": caller.caller_id,
            "role": caller.role,
            "feedback_id": feedback_id,
            "student_id": student["student_id"],
            "text": clean_text,
        }
    )
    return {
        "feedback": {
            "feedback_id": feedback_id,
            "student_id": student["student_id"],
        }
    }


TOOL_HANDLERS: dict[str, Callable[[DataStore, CallerContext, dict[str, Any]], dict[str, Any]]] = {
    "list_students": _handle_list_students,
    "get_roadmap": _handle_get_roadmap,
    "list_sessions": _handle_list_sessions,
    "get_progress": _handle_get_progress,
    "search_faqs": _handle_search_faqs,
    "reschedule_session": _handle_reschedule_session,
    "escalate_to_coach": _handle_escalate_to_coach,
    "log_feedback": _handle_log_feedback,
}
