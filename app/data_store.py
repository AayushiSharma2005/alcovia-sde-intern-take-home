"""Read-only dataset loader, normalizer, in-memory runtime state, and action log."""

from __future__ import annotations

from datetime import datetime
import json
from pathlib import Path
from typing import Any

from app.policy import (
    IST,
    normalize_id,
    normalize_student_name,
    parse_progress_log_date,
)

PROJECT_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_DATA_DIR = PROJECT_ROOT / "data"
DEFAULT_ACTIONS_LOG = PROJECT_ROOT / "actions_log.jsonl"


class DataStore:
    """In-memory operational store backed by pristine JSON fixtures and actions_log.jsonl."""

    def __init__(
        self,
        data_dir: Path | str = DEFAULT_DATA_DIR,
        actions_log_path: Path | str = DEFAULT_ACTIONS_LOG,
    ) -> None:
        self.data_dir = Path(data_dir)
        self.actions_log_path = Path(actions_log_path)

        self.now: datetime
        self.students: dict[str, dict[str, Any]] = {}
        self.parents: dict[str, dict[str, Any]] = {}
        self.coaches: dict[str, dict[str, Any]] = {}
        self.roadmaps: dict[str, dict[str, Any]] = {}
        self.sessions: dict[str, dict[str, Any]] = {}
        self.progress_logs: list[dict[str, Any]] = []
        self.faqs: list[dict[str, Any]] = []

        self.reschedule_counts: dict[tuple[str, int, int], int] = {}
        self._task_seq = 0
        self._feedback_seq = 0

        self.reload(clear_log=False)

    def _read_json(self, filename: str) -> Any:
        path = self.data_dir / filename
        with path.open("r", encoding="utf-8") as fh:
            return json.load(fh)

    def reload(self, clear_log: bool = False) -> None:
        """Load pristine dataset from disk, normalizing messy records without mutating data/."""
        meta = self._read_json("meta.json")
        now_raw = meta["now"]
        now_norm = now_raw[:-1] + "+00:00" if now_raw.endswith(("Z", "z")) else now_raw
        self.now = datetime.fromisoformat(now_norm).astimezone(IST)

        # Students (fix leading whitespace / lowercase names)
        self.students = {}
        for item in self._read_json("students.json"):
            sid = normalize_id(item["student_id"])
            self.students[sid] = {
                **item,
                "student_id": sid,
                "coach_id": normalize_id(item["coach_id"]),
                "parent_ids": [normalize_id(p) for p in item.get("parent_ids", [])],
                "name": normalize_student_name(item["name"]),
            }

        # Parents
        self.parents = {}
        for item in self._read_json("parents.json"):
            pid = normalize_id(item["parent_id"])
            self.parents[pid] = {
                **item,
                "parent_id": pid,
                "student_ids": [normalize_id(s) for s in item.get("student_ids", [])],
            }

        # Coaches
        self.coaches = {}
        for item in self._read_json("coaches.json"):
            cid = normalize_id(item["coach_id"])
            self.coaches[cid] = {
                **item,
                "coach_id": cid,
                "student_ids": [normalize_id(s) for s in item.get("student_ids", [])],
            }

        # Roadmaps
        self.roadmaps = {}
        for item in self._read_json("roadmaps.json"):
            sid = normalize_id(item["student_id"])
            self.roadmaps[sid] = {**item, "student_id": sid}

        # Sessions (deduplicate duplicate IDs like S057; normalize UTC 'Z' to IST +05:30)
        self.sessions = {}
        for item in self._read_json("sessions.json"):
            sess_id = normalize_id(item["session_id"])
            if sess_id in self.sessions:
                continue
            start_raw = item["start"]
            start_norm = (
                start_raw[:-1] + "+00:00"
                if start_raw.endswith(("Z", "z"))
                else start_raw
            )
            start_dt = datetime.fromisoformat(start_norm).astimezone(IST)
            self.sessions[sess_id] = {
                "session_id": sess_id,
                "student_id": normalize_id(item["student_id"]),
                "mentor_id": normalize_id(item["mentor_id"]),
                "mentor_name": item["mentor_name"],
                "type": item["type"],
                "start_dt": start_dt,
                "duration_min": item["duration_min"],
                "status": item["status"],
                "internal_note": item.get("internal_note") or "",
                "summary_for_family": item.get("summary_for_family") or "",
            }

        # Progress logs (normalize student_id casing like 'st003' and DD/MM/YYYY dates)
        self.progress_logs = []
        for item in self._read_json("progress_logs.json"):
            sid = normalize_id(item["student_id"])
            d_obj = parse_progress_log_date(item["date"])
            self.progress_logs.append(
                {
                    "log_id": item["log_id"],
                    "student_id": sid,
                    "date_obj": d_obj,
                    "text": item["text"],
                    "logged_by": item.get("logged_by"),
                }
            )

        # FAQs (deduplicate superseded policies by normalized question, keeping newest updated_at)
        by_question: dict[str, dict[str, Any]] = {}
        for item in self._read_json("faqs.json"):
            q_key = " ".join(item["question"].strip().lower().split())
            existing = by_question.get(q_key)
            if existing is None or item["updated_at"] > existing["updated_at"]:
                by_question[q_key] = item
        self.faqs = list(by_question.values())

        self.reschedule_counts = {}
        self._task_seq = 0
        self._feedback_seq = 0

        if clear_log:
            self.actions_log_path.write_text("", encoding="utf-8")

    def reset(self) -> None:
        self.reload(clear_log=True)

    def next_task_id(self) -> str:
        self._task_seq += 1
        return f"T-{self._task_seq:04d}"

    def next_feedback_id(self) -> str:
        self._feedback_seq += 1
        return f"FB-{self._feedback_seq:04d}"

    def record_reschedule(self, student_id: str) -> None:
        key = (student_id, self.now.year, self.now.month)
        self.reschedule_counts[key] = self.reschedule_counts.get(key, 0) + 1

    def append_action_log(self, entry: dict[str, Any]) -> None:
        self.actions_log_path.parent.mkdir(parents=True, exist_ok=True)
        with self.actions_log_path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(entry, ensure_ascii=False) + "\n")
