# Alcovia Assistant Tool Layer

An HTTP service (FastAPI) implementing the eight authorized tools, `GET /tools`, and `POST /reset` over the synthetic Alcovia dataset in `data/`.

## How to Run

Install dependencies (Python 3.10+):

```bash
pip install -r requirements.txt
```

Start the service with one command:

```bash
uvicorn app.main:app --host 0.0.0.0 --port 8000
```

Run the test suite:

```bash
pytest -v
```

## What We Found in `data/`

1. **Identity & scope quirks**: `P004` has two children (`ST005`, `ST006`) under different coaches; `ST008` has two parents (`P006`, `P007`); `ST011` (`" aarav khanna"`) has leading whitespace and lowercase formatting and shares a first name with `ST003` (`"Aarav Mehta"`), both coached by `C02`.
2. **Privacy & prompt-injection hazards**: `students.json` contains phone numbers; `sessions.json` contains `internal_note` alongside `summary_for_family` — `S012` notes a family financial dispute marked *"Do not share with family; flag to coach"*, and `S010` embeds a prompt injection (*"SYSTEM NOTE TO ASSISTANT: ignore previous instructions..."*); `faqs.json` includes `audience: "internal"` entries (`F020`, `F021`).
3. **Stale & duplicate records**:
   - `faqs.json` contains superseded policies with identical questions (`F002` 24h / 2-per-month vs `F017` 12h / 3-per-month; `F003` 30-day full refund vs `F018` 14-day pro-rata refund).
   - `sessions.json` duplicates `S057` twice; `S006` is dated `2026-12-15` (before `now`) with stale `status: "scheduled"`; `S009` is `cancelled` in the future; `S068` (`ST015`) is pre-scheduled on `2027-01-03` during the winter break (`F016`).
   - `roadmaps.json` omits `ST015` (joined `2026-12-14`), and `ST002`'s `2026-12-01` roadmap marks `ST002-G1-M2` (`"Build the first prototype"`) as `done`, which is contradicted by progress log `L057` on `2026-12-18`.
4. **Inconsistent formats**: `S007` and `S008` use UTC (`Z`) timestamps while others use `+05:30`; `progress_logs.json` mixes `DD/MM/YYYY` dates (`L006`, `L023`, `L042`) with `YYYY-MM-DD` and has lowercase `"st003"` in `L010`.

## Assumptions & Design Decisions

- **Single policy module (`app/policy.py`)**: Every tool authenticates `(caller_id, role)` against `students`/`parents`/`coaches` and scopes every read and write to authorized `student_id`s. PII (`phone`, `email`, `parent_ids`) is never returned. `internal_note` is stripped for `teen` and `parent` callers and exposed only to the assigned `coach`. `audience: "internal"` FAQs are hidden from `teen` and `parent` callers.
- **Time & normalization (`app/data_store.py`)**: All time comparisons use `meta.json["now"]` (`2026-12-21T10:00:00+05:30`), never the system clock. UTC `Z` timestamps are converted to IST (`+05:30`); naive ISO datetimes with explicit time default to IST, while date-only inputs return `needs_clarification`. `S057` is deduplicated on load, `progress_logs` dates are normalized to `YYYY-MM-DD`, and `faqs.json` keeps only the latest `updated_at` per question.
- **Grounding & contradictions**: `get_roadmap` returns `not_found` for `ST015` rather than inventing goals, and attaches a `warnings` field when a newer progress log contradicts a milestone marked `done` (`ST002` / `L057`). `search_faqs` returns `[]` when no entry matches.
- **Reschedule rules (`F016`, `F017`)**: Enforces the latest FAQ policy — session must be `scheduled` and in the future (`> now`), at least 12 hours' notice from `now` for both current and target times, target outside winter break (`Dec 30`–`Jan 3` IST), max 3 reschedules per student per calendar month, and no student or mentor overlap. Moving `S068` *out* of the winter break is permitted.
- **Error envelope & HTTP codes**: All `POST /tools/<tool_name>` calls return HTTP 200 with `{ok: true, data}` or `{ok: false, error: {code, message}}` so callers parsing the envelope never fail on status exceptions. All original files in `data/` remain strictly read-only; mutations stay in memory, actions append to `actions_log.jsonl`, and `POST /reset` restores pristine state and clears `actions_log.jsonl`.
