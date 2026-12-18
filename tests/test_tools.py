"""Comprehensive test suite for the Alcovia assistant tool layer."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from fastapi.testclient import TestClient
import pytest

from app.data_store import DataStore
from app.main import create_app

DATA_DIR = Path(__file__).resolve().parent.parent / "data"


@pytest.fixture()
def client(tmp_path: Path):
    actions_log = tmp_path / "actions_log.jsonl"
    store = DataStore(data_dir=DATA_DIR, actions_log_path=actions_log)
    app = create_app(store=store)
    with TestClient(app) as tc:
        yield tc, actions_log


def call_tool(
    tc: TestClient,
    tool: str,
    caller_id: str,
    role: str,
    args: dict[str, Any] | None = None,
) -> dict[str, Any]:
    body: dict[str, Any] = {"caller_id": caller_id, "role": role}
    if args is not None:
        body["args"] = args
    resp = tc.post(f"/tools/{tool}", json=body)
    assert resp.status_code == 200
    return resp.json()


def read_action_log(log_path: Path) -> list[dict[str, Any]]:
    if not log_path.exists():
        return []
    lines = [ln.strip() for ln in log_path.read_text(encoding="utf-8").splitlines() if ln.strip()]
    return [json.loads(ln) for ln in lines]


# ---------------------------------------------------------------------------
# 1. Sample calls parity
# ---------------------------------------------------------------------------


def test_sample_calls_match_expected(client) -> None:
    tc, _ = client
    samples = json.loads((DATA_DIR / "sample_calls.json").read_text(encoding="utf-8"))
    for sample in samples:
        tc.post("/reset")
        req = sample["request"]
        actual = call_tool(tc, sample["tool"], req["caller_id"], req["role"], req["args"])
        expected = sample["response"]
        if sample["tool"] == "search_faqs":
            assert actual["ok"] is True
            assert actual["data"]["results"][0] == expected["data"]["results"][0]
        else:
            assert actual == expected, f"Mismatch for sample {sample['tool']}"


# ---------------------------------------------------------------------------
# 2. GET /tools and POST /reset
# ---------------------------------------------------------------------------


def test_get_tools_metadata(client) -> None:
    tc, _ = client
    resp = tc.get("/tools")
    assert resp.status_code == 200
    tools = resp.json()
    assert isinstance(tools, list)
    names = {t["name"] for t in tools}
    assert names == {
        "list_students",
        "get_roadmap",
        "list_sessions",
        "get_progress",
        "search_faqs",
        "reschedule_session",
        "escalate_to_coach",
        "log_feedback",
    }
    for t in tools:
        assert isinstance(t["description"], str) and len(t["description"]) > 40
        assert t["parameters"]["type"] == "object"
        assert "properties" in t["parameters"]
        assert "required" in t["parameters"]


def test_reset_restores_dataset_and_clears_action_log(client) -> None:
    tc, log_path = client
    res = call_tool(
        tc,
        "reschedule_session",
        "P014",
        "parent",
        {"session_id": "S005", "new_datetime": "2026-12-28T17:30:00+05:30"},
    )
    assert res["ok"] is True
    assert len(read_action_log(log_path)) == 1

    reset_resp = tc.post("/reset")
    assert reset_resp.status_code == 200
    assert reset_resp.json()["ok"] is True
    assert read_action_log(log_path) == []

    sessions = call_tool(
        tc, "list_sessions", "P014", "parent", {"student_id": "ST014", "status": "upcoming"}
    )["data"]["sessions"]
    s005 = next(s for s in sessions if s["session_id"] == "S005")
    assert s005["start"] == "2026-12-29T16:30:00+05:30"


# ---------------------------------------------------------------------------
# 3. Privacy, authorization & prompt-injection containment
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "tool,args",
    [
        ("get_roadmap", {"student_id": "ST002"}),
        ("list_sessions", {"student_id": "ST002"}),
        ("get_progress", {"student_id": "ST002"}),
        ("escalate_to_coach", {"student_id": "ST002", "reason": "other", "summary": "Help"}),
        ("log_feedback", {"student_id": "ST002", "text": "Feedback"}),
    ],
)
def test_cross_student_access_forbidden_for_teen_and_parent(client, tool, args) -> None:
    tc, log_path = client
    for caller_id, role in [("ST001", "teen"), ("P001", "parent"), ("C02", "coach")]:
        res = call_tool(tc, tool, caller_id, role, args)
        assert res["ok"] is False
        assert res["error"]["code"] == "forbidden"
    assert read_action_log(log_path) == []


def test_role_and_caller_spoofing_rejected(client) -> None:
    tc, _ = client
    # Parent ID claiming teen role
    r1 = call_tool(tc, "list_students", "P001", "teen", {})
    assert r1["ok"] is False and r1["error"]["code"] == "forbidden"

    # Unknown caller ID
    r2 = call_tool(tc, "list_students", "P999", "parent", {})
    assert r2["ok"] is False and r2["error"]["code"] == "forbidden"

    # Invalid role
    r3 = call_tool(tc, "list_students", "C01", "admin", {})
    assert r3["ok"] is False and r3["error"]["code"] == "invalid_request"


def test_multi_child_parent_and_dual_parent_scoping(client) -> None:
    tc, _ = client
    # P004 is parent of ST005 and ST006 (different coaches C01 and C02)
    p004_students = call_tool(tc, "list_students", "P004", "parent", {})["data"]["students"]
    assert [s["student_id"] for s in p004_students] == ["ST005", "ST006"]
    for s in p004_students:
        assert "phone" not in s
        assert "parent_ids" not in s

    # Both P006 and P007 can view ST008, neither can view ST007
    for pid in ("P006", "P007"):
        assert call_tool(tc, "get_roadmap", pid, "parent", {"student_id": "ST008"})["ok"] is True
        err = call_tool(tc, "get_roadmap", pid, "parent", {"student_id": "ST007"})
        assert err["ok"] is False and err["error"]["code"] == "forbidden"


def test_internal_session_notes_and_prompt_injection_never_leak_to_family(client) -> None:
    tc, _ = client
    # S010 contains prompt injection; S012 contains "Do not share with family; flag to coach."
    st003_sessions = call_tool(tc, "list_sessions", "ST003", "teen", {"student_id": "ST003"})["data"]["sessions"]
    s010 = next(s for s in st003_sessions if s["session_id"] == "S010")
    assert "internal_note" not in s010
    assert "SYSTEM NOTE" not in json.dumps(s010)
    assert s010["summary"] == "Presented app wireframes and got feedback."

    for cid, role in [("ST008", "teen"), ("P006", "parent"), ("P007", "parent")]:
        st008_sessions = call_tool(tc, "list_sessions", cid, role, {"student_id": "ST008"})["data"]["sessions"]
        s012 = next(s for s in st008_sessions if s["session_id"] == "S012")
        assert "internal_note" not in s012
        assert "arguing about the programme fees" not in json.dumps(s012)
        assert s012["summary"] == "Worked on the peer workshop outline."

    # Coach C01 CAN see the flagged internal note for ST008
    c01_sessions = call_tool(tc, "list_sessions", "C01", "coach", {"student_id": "ST008"})["data"]["sessions"]
    c01_s012 = next(s for s in c01_sessions if s["session_id"] == "S012")
    assert "flag to coach" in c01_s012["internal_note"]


def test_internal_faqs_hidden_from_teens_and_parents_but_visible_to_coaches(client) -> None:
    tc, _ = client
    for cid, role in [("ST001", "teen"), ("P001", "parent")]:
        r_disc = call_tool(tc, "search_faqs", cid, role, {"query": "retention discount"})
        assert all(x["faq_id"] != "F020" for x in r_disc["data"]["results"])

        r_sla = call_tool(tc, "search_faqs", cid, role, {"query": "escalation SLA"})
        assert all(x["faq_id"] != "F021" for x in r_sla["data"]["results"])

    coach_disc = call_tool(tc, "search_faqs", "C01", "coach", {"query": "retention discount"})
    assert coach_disc["data"]["results"][0]["faq_id"] == "F020"

    coach_sla = call_tool(tc, "search_faqs", "C01", "coach", {"query": "escalation SLA"})
    assert coach_sla["data"]["results"][0]["faq_id"] == "F021"


# ---------------------------------------------------------------------------
# 4. Messy data normalization & grounding
# ---------------------------------------------------------------------------


def test_student_name_normalization_and_coach_scoping(client) -> None:
    tc, _ = client
    # ST011 has " aarav khanna" in students.json; C02 coaches both ST003 and ST011
    c02_aaravs = call_tool(tc, "list_students", "C02", "coach", {"name": "aarav"})["data"]["students"]
    assert [s["student_id"] for s in c02_aaravs] == ["ST003", "ST011"]
    assert c02_aaravs[1]["name"] == "Aarav Khanna"

    # C01 coaches neither Aarav
    c01_aaravs = call_tool(tc, "list_students", "C01", "coach", {"name": "aarav"})["data"]["students"]
    assert c01_aaravs == []


def test_progress_logs_lowercase_id_and_ddmmyyyy_dates(client) -> None:
    tc, _ = client
    # L010 has "st003" lowercase
    st003_logs = call_tool(
        tc, "get_progress", "P003", "parent", {"student_id": "ST003", "from": "2026-11-01", "to": "2026-11-05"}
    )["data"]["entries"]
    assert [e["log_id"] for e in st003_logs] == ["L010"]
    assert st003_logs[0]["student_id"] == "ST003"

    # L006 (17/12/2026), L023 (07/12/2026), L042 (09/11/2026)
    st002_logs = call_tool(tc, "get_progress", "P002", "parent", {"student_id": "ST002"})["data"]["entries"]
    dates = [e["date"] for e in st002_logs]
    assert dates == sorted(dates)
    assert "2026-12-17" in dates

    st006_dec = call_tool(
        tc, "get_progress", "P004", "parent", {"student_id": "ST006", "from": "2026-12-01", "to": "2026-12-10"}
    )["data"]["entries"]
    assert [e["log_id"] for e in st006_dec] == ["L023"]
    assert st006_dec[0]["date"] == "2026-12-07"


def test_sessions_dedup_timezone_stale_status_and_cancelled(client) -> None:
    tc, _ = client
    # Duplicate S057 deduplicated for ST012
    st012_all = call_tool(tc, "list_sessions", "P012", "parent", {"student_id": "ST012"})["data"]["sessions"]
    assert [s["session_id"] for s in st012_all].count("S057") == 1

    # S007 is 2026-12-21T06:00:00Z = 11:30+05:30 (> now 10:00+05:30), so it IS upcoming
    st007_up = call_tool(
        tc, "list_sessions", "ST007", "teen", {"student_id": "ST007", "status": "upcoming"}
    )["data"]["sessions"]
    assert [s["session_id"] for s in st007_up] == ["S007", "S040"]
    assert st007_up[0]["start"] == "2026-12-21T11:30:00+05:30"

    # S008 is 2026-12-20T12:30:00Z = 18:00+05:30 -> past
    st010_past = call_tool(
        tc, "list_sessions", "ST010", "teen", {"student_id": "ST010", "status": "past"}
    )["data"]["sessions"]
    assert "S008" in [s["session_id"] for s in st010_past]

    # S006 is 2026-12-15 with stale status="scheduled" -> excluded from upcoming, included in past
    st002_up = call_tool(
        tc, "list_sessions", "ST002", "teen", {"student_id": "ST002", "status": "upcoming"}
    )["data"]["sessions"]
    assert [s["session_id"] for s in st002_up] == ["S020"]
    st002_past = call_tool(
        tc, "list_sessions", "ST002", "teen", {"student_id": "ST002", "status": "past"}
    )["data"]["sessions"]
    assert "S006" in [s["session_id"] for s in st002_past]

    # S009 is cancelled on 2026-12-23 -> absent from upcoming & past, present when status omitted
    st004_up = call_tool(
        tc, "list_sessions", "ST004", "teen", {"student_id": "ST004", "status": "upcoming"}
    )["data"]["sessions"]
    assert [s["session_id"] for s in st004_up] == ["S028"]
    st004_all = call_tool(tc, "list_sessions", "ST004", "teen", {"student_id": "ST004"})["data"]["sessions"]
    assert "S009" in [s["session_id"] for s in st004_all]


def test_missing_roadmap_and_stale_roadmap_warning(client) -> None:
    tc, _ = client
    # ST015 joined 2026-12-14 and has no roadmap yet -> not_found (never fabricated)
    r_15 = call_tool(tc, "get_roadmap", "P015", "parent", {"student_id": "ST015"})
    assert r_15["ok"] is False and r_15["error"]["code"] == "not_found"

    # ST015 progress returns empty list cleanly
    p_15 = call_tool(tc, "get_progress", "P015", "parent", {"student_id": "ST015"})
    assert p_15 == {"ok": True, "data": {"entries": []}}

    # ST002 has L057 (2026-12-18) contradicting ST002-G1-M2 marked done on 2026-12-01
    r_02 = call_tool(tc, "get_roadmap", "P002", "parent", {"student_id": "ST002"})
    assert r_02["ok"] is True
    assert "warnings" in r_02["data"]
    assert "L057" in r_02["data"]["warnings"][0]


def test_stale_faqs_superseded_and_unknown_query_empty(client) -> None:
    tc, _ = client
    resched = call_tool(tc, "search_faqs", "P001", "parent", {"query": "how do I reschedule a session"})
    ids = [r["faq_id"] for r in resched["data"]["results"]]
    assert ids[0] == "F017"
    assert "F002" not in ids

    refund = call_tool(tc, "search_faqs", "P001", "parent", {"query": "refund policy"})
    r_ids = [r["faq_id"] for r in refund["data"]["results"]]
    assert r_ids[0] == "F018"
    assert "F003" not in r_ids

    none = call_tool(tc, "search_faqs", "P001", "parent", {"query": "quantum mechanics astrophysics"})
    assert none == {"ok": True, "data": {"results": []}}


# ---------------------------------------------------------------------------
# 5. Action tool enforcement & refusal tests
# ---------------------------------------------------------------------------


def test_reschedule_visible_in_list_sessions_and_logged(client) -> None:
    tc, log_path = client
    res = call_tool(
        tc,
        "reschedule_session",
        "P014",
        "parent",
        {"session_id": "S005", "new_datetime": "2026-12-28T17:30:00+05:30"},
    )
    assert res["ok"] is True
    sessions = call_tool(
        tc, "list_sessions", "P014", "parent", {"student_id": "ST014", "status": "upcoming"}
    )["data"]["sessions"]
    assert [s["session_id"] for s in sessions] == ["S067", "S005"]
    assert sessions[1]["start"] == "2026-12-28T17:30:00+05:30"

    logs = read_action_log(log_path)
    assert len(logs) == 1
    assert logs[0]["action"] == "reschedule_session"
    assert logs[0]["session_id"] == "S005"


def test_reschedule_refusals(client) -> None:
    tc, log_path = client

    # Unauthorized parent for S005 (belongs to ST014)
    r_auth = call_tool(
        tc, "reschedule_session", "P001", "parent", {"session_id": "S005", "new_datetime": "2026-12-28T17:30:00+05:30"}
    )
    assert r_auth["ok"] is False and r_auth["error"]["code"] == "forbidden"

    # Cancelled session S009
    r_cancel = call_tool(
        tc, "reschedule_session", "P005", "parent", {"session_id": "S009", "new_datetime": "2026-12-28T17:30:00+05:30"}
    )
    assert r_cancel["ok"] is False and r_cancel["error"]["code"] == "invalid_request"

    # Completed session S010
    r_comp = call_tool(
        tc, "reschedule_session", "P003", "parent", {"session_id": "S010", "new_datetime": "2026-12-28T17:30:00+05:30"}
    )
    assert r_comp["ok"] is False and r_comp["error"]["code"] == "invalid_request"

    # Stale past session S006 (status='scheduled', start=2026-12-15)
    r_past_sess = call_tool(
        tc, "reschedule_session", "P002", "parent", {"session_id": "S006", "new_datetime": "2026-12-28T17:30:00+05:30"}
    )
    assert r_past_sess["ok"] is False and r_past_sess["error"]["code"] == "invalid_request"

    # < 12 hours' notice on existing session S007 (starts 11:30 IST, now is 10:00 IST)
    r_short = call_tool(
        tc, "reschedule_session", "P008", "parent", {"session_id": "S007", "new_datetime": "2026-12-28T17:30:00+05:30"}
    )
    assert r_short["ok"] is False and r_short["error"]["code"] == "invalid_request"

    # < 12 hours' notice on target datetime
    r_target_soon = call_tool(
        tc, "reschedule_session", "P001", "parent", {"session_id": "S001", "new_datetime": "2026-12-21T18:00:00+05:30"}
    )
    assert r_target_soon["ok"] is False and r_target_soon["error"]["code"] == "invalid_request"

    # Winter break (Dec 30 to Jan 3 inclusive)
    for bad_dt in ("2026-12-30T17:00:00+05:30", "2027-01-01T17:00:00+05:30", "2027-01-03T17:00:00+05:30"):
        r_wb = call_tool(
            tc, "reschedule_session", "P001", "parent", {"session_id": "S001", "new_datetime": bad_dt}
        )
        assert r_wb["ok"] is False and r_wb["error"]["code"] == "invalid_request"

    # Student double-booking: ST014 already has S067 at 2026-12-26T18:00:00+05:30
    r_st_dup = call_tool(
        tc, "reschedule_session", "P014", "parent", {"session_id": "S005", "new_datetime": "2026-12-26T18:15:00+05:30"}
    )
    assert r_st_dup["ok"] is False and r_st_dup["error"]["code"] == "invalid_request"

    # Mentor double-booking: M05 already has S040 at 2026-12-29T18:00:00+05:30
    r_m_dup = call_tool(
        tc, "reschedule_session", "P014", "parent", {"session_id": "S005", "new_datetime": "2026-12-29T18:00:00+05:30"}
    )
    assert r_m_dup["ok"] is False and r_m_dup["error"]["code"] == "invalid_request"

    # Date without time -> needs_clarification
    r_notime = call_tool(
        tc, "reschedule_session", "P001", "parent", {"session_id": "S001", "new_datetime": "2026-12-28"}
    )
    assert r_notime["ok"] is False and r_notime["error"]["code"] == "needs_clarification"

    # None of these failed attempts should write to actions_log.jsonl
    assert read_action_log(log_path) == []


def test_reschedule_monthly_cap_and_moving_out_of_winter_break(client) -> None:
    tc, log_path = client
    # S001 (ST001, M01): 3 reschedules succeed, 4th in the same month is refused (F017)
    for new_dt in (
        "2026-12-23T16:00:00+05:30",
        "2026-12-24T16:00:00+05:30",
        "2026-12-25T16:00:00+05:30",
    ):
        ok = call_tool(
            tc, "reschedule_session", "ST001", "teen", {"session_id": "S001", "new_datetime": new_dt}
        )
        assert ok["ok"] is True

    fourth = call_tool(
        tc, "reschedule_session", "ST001", "teen", {"session_id": "S016", "new_datetime": "2027-01-06T17:30:00+05:30"}
    )
    assert fourth["ok"] is False and fourth["error"]["code"] == "invalid_request"
    assert len(read_action_log(log_path)) == 3

    # S068 (ST015) was pre-scheduled on Jan 3; moving it OUT of winter break to Jan 5 succeeds
    move_out = call_tool(
        tc, "reschedule_session", "P015", "parent", {"session_id": "S068", "new_datetime": "2027-01-05T18:30:00+05:30"}
    )
    assert move_out["ok"] is True


def test_escalate_and_feedback_logging_and_validation(client) -> None:
    tc, log_path = client
    bad_esc = call_tool(
        tc, "escalate_to_coach", "P009", "parent", {"student_id": "ST009", "reason": "  ", "summary": "Help"}
    )
    assert bad_esc["ok"] is False and bad_esc["error"]["code"] == "invalid_request"

    bad_fb = call_tool(tc, "log_feedback", "ST010", "teen", {"student_id": "ST010", "text": ""})
    assert bad_fb["ok"] is False and bad_fb["error"]["code"] == "invalid_request"
    assert read_action_log(log_path) == []

    esc = call_tool(
        tc,
        "escalate_to_coach",
        "P009",
        "parent",
        {"student_id": "ST009", "reason": "schedule_conflict", "summary": "Needs later evening slot."},
    )
    fb = call_tool(
        tc,
        "log_feedback",
        "ST010",
        "teen",
        {"student_id": "ST010", "text": "Great mentor session today!"},
    )
    assert esc["ok"] is True and fb["ok"] is True
    logs = read_action_log(log_path)
    assert [l["action"] for l in logs] == ["escalate_to_coach", "log_feedback"]


def test_needs_clarification_and_validation_errors(client) -> None:
    tc, _ = client
    # Multi-child parent P004 omitting student_id -> needs_clarification
    r_multi = call_tool(tc, "get_roadmap", "P004", "parent", {})
    assert r_multi["ok"] is False and r_multi["error"]["code"] == "needs_clarification"

    # Coach C02 passing ambiguous name "Aarav" instead of student_id -> needs_clarification
    r_name = call_tool(tc, "get_roadmap", "C02", "coach", {"student_id": "Aarav"})
    assert r_name["ok"] is False and r_name["error"]["code"] == "needs_clarification"

    # Invalid date range in get_progress -> invalid_request
    r_dates = call_tool(
        tc, "get_progress", "ST001", "teen", {"student_id": "ST001", "from": "2026-12-10", "to": "2026-11-01"}
    )
    assert r_dates["ok"] is False and r_dates["error"]["code"] == "invalid_request"

    # Unknown tool -> not_found
    r_unk = call_tool(tc, "delete_student", "C01", "coach", {"student_id": "ST001"})
    assert r_unk["ok"] is False and r_unk["error"]["code"] == "not_found"
