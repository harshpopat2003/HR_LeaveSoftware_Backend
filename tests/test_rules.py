"""Pure rule functions: no database."""

from datetime import date

import pytest
from pydantic import ValidationError

from app.rules import leave_rules as R

A = R.EmpFacts("A", date(2020, 3, 15), True)
B = R.EmpFacts("B", date(2019, 9, 5), True)


def lv(code: str, s: str, e: str, status: str = "approved", id: int | None = None) -> R.LeaveFacts:
    return R.LeaveFacts(code, date.fromisoformat(s), date.fromisoformat(e), status, id)


@pytest.mark.parametrize(
    ("d", "n", "expected"),
    [
        (date(2024, 2, 29), 1, date(2025, 2, 28)),
        (date(2024, 2, 29), 4, date(2028, 2, 29)),
        (date(2023, 6, 1), 2, date(2025, 6, 1)),
    ],
)
def test_add_years(d: date, n: int, expected: date) -> None:
    assert R.add_years(d, n) == expected


def test_leave_days_inclusive_and_weekends() -> None:
    assert R.leave_days(date(2026, 1, 1), date(2026, 1, 1)) == 1
    assert R.leave_days(date(2026, 1, 1), date(2026, 1, 31)) == 31
    assert R.leave_days(date(2026, 1, 5), date(2026, 1, 1)) == 0
    no_weekends = R.RulesConfig(countWeekends=False)
    # Mon 5 Jan 2026 to Sun 11 Jan 2026: 5 working days
    assert R.leave_days(date(2026, 1, 5), date(2026, 1, 11), no_weekends) == 5


def test_overlap_and_months() -> None:
    assert (
        R.overlap_days(date(2025, 12, 25), date(2026, 1, 5), date(2026, 1, 1), date(2026, 12, 31), R.DEFAULT_RULES) == 5
    )
    assert (
        R.overlap_days(date(2025, 1, 1), date(2025, 1, 5), date(2026, 1, 1), date(2026, 12, 31), R.DEFAULT_RULES) == 0
    )
    assert R.months_between(date(2020, 3, 15), date(2020, 4, 14)) == 0
    assert R.months_between(date(2020, 3, 15), date(2020, 4, 15)) == 1
    assert R.months_between(date(2021, 1, 1), date(2020, 1, 1)) == 0


@pytest.mark.parametrize(
    ("joined", "today", "text"),
    [
        (date(2026, 11, 1), date(2026, 11, 27), "Less than a month"),
        (date(2025, 11, 27), date(2026, 11, 27), "1 year"),
        (date(2019, 3, 1), date(2026, 11, 27), "7 years 8 months"),
        (date(2026, 9, 27), date(2026, 11, 27), "2 months"),
    ],
)
def test_service_text(joined: date, today: date, text: str) -> None:
    assert R.service_text(joined, today) == text


def test_category_a_calendar_year_and_prorate() -> None:
    p = R.annual_period(A, date(2026, 6, 1))
    assert (p.start, p.end, p.label) == (date(2026, 1, 1), date(2026, 12, 31), "2026")
    assert R.annual_entitlement(A, p, date(2026, 6, 1)) == 30
    new = R.EmpFacts("A", date(2026, 11, 2))
    assert (
        R.annual_entitlement(new, R.annual_period(new, date(2026, 11, 27)), date(2026, 11, 27)) == 5
    )  # 2 of 12 months
    no_pro = R.RulesConfig(categoryA_prorateFirstYear=False)
    assert R.annual_entitlement(new, R.annual_period(new, date(2026, 11, 27), no_pro), date(2026, 11, 27), no_pro) == 30


def test_category_b_cycles_from_joining() -> None:
    p = R.annual_period(B, date(2026, 11, 27))
    assert (p.start, p.end) == (date(2025, 9, 5), date(2027, 9, 4))
    assert R.annual_entitlement(B, p, date(2026, 11, 27)) == 60
    accrue = R.RulesConfig(categoryB_grantMode="accrue")
    # 14 of 24 months into the cycle
    assert R.annual_entitlement(B, p, date(2026, 11, 27), accrue) == 35
    # first day of a new cycle
    assert R.annual_period(B, date(2027, 9, 5)).start == date(2027, 9, 5)


def test_balances_used_pending_adjusted() -> None:
    leaves = [
        lv("annual", "2026-02-01", "2026-02-10"),  # 10 approved
        lv("annual", "2026-12-20", "2026-12-24", "pending"),  # 5 pending
        lv("annual", "2025-12-30", "2026-01-02"),  # 2 of 4 days fall in 2026
        lv("annual", "2026-03-01", "2026-03-05", "rejected"),
        lv("emergency", "2026-05-01", "2026-05-02"),
    ]
    adj = [R.AdjustmentFacts("annual", 2.5, date(2026, 1, 1)), R.AdjustmentFacts("annual", 9, date(2025, 1, 1))]
    bal = {b.type_code: b for b in R.balances(A, leaves, date(2026, 11, 27), adjustments=adj)}
    assert bal["annual"].used == 12
    assert bal["annual"].pending == 5
    assert bal["annual"].adjusted == 2.5
    assert bal["annual"].remaining == 30 + 2.5 - 12
    assert bal["emergency"].used == 2 and bal["emergency"].remaining == 3
    assert bal["other"].remaining == 10


def test_validate_leave() -> None:
    others = [
        lv("annual", "2026-03-01", "2026-03-10", id=1),
        lv("annual", "2026-04-01", "2026-04-03", "rejected", id=2),
    ]
    ok = R.validate_leave(A, "annual", date(2026, 4, 1), date(2026, 4, 5), others)
    assert ok.ok and ok.days == 5 and not ok.warnings
    clash = R.validate_leave(A, "annual", date(2026, 3, 10), date(2026, 3, 12), others)
    assert not clash.ok and "Overlaps" in clash.errors[0]
    # editing leave 1 itself is not a clash
    assert R.validate_leave(A, "annual", date(2026, 3, 2), date(2026, 3, 9), others, exclude_id=1).ok
    back = R.validate_leave(A, "annual", date(2026, 3, 9), date(2026, 3, 1), others)
    assert not back.ok and "before the start" in back.errors[0]
    early = R.validate_leave(A, "annual", date(2020, 1, 1), date(2020, 1, 2), [])
    assert not early.ok and "joining date" in early.errors[0]
    long = R.validate_leave(A, "annual", date(2026, 6, 1), date(2026, 7, 31), others)
    assert long.ok and "go negative" in long.warnings[0]
    custom = R.validate_leave(A, "study", date(2026, 6, 1), date(2026, 7, 31), others)
    assert custom.ok and not custom.warnings
    emergency = R.validate_leave(A, "emergency", date(2026, 6, 1), date(2026, 7, 31), others)
    assert emergency.ok and not emergency.warnings  # no limit on emergency or other leave


def test_ticket_info_follows_joining_date_schedule() -> None:
    """S, 2026-12-14: tickets are always due on joining + k x cycle; an early or late ticket covers its own cycle."""
    today = date(2026, 11, 27)
    a = R.EmpFacts("A", date(2020, 1, 10), True)
    early = R.ticket_info(a, [date(2025, 11, 1)], today)  # early for the 10 Jan 2026 cycle
    assert early.next_due == date(2027, 1, 10) and not early.overdue
    missed = R.ticket_info(a, [date(2024, 12, 1)], today)  # covers 10 Jan 2025; 10 Jan 2026 was missed
    assert missed.next_due == date(2026, 1, 10) and missed.overdue and missed.due_soon
    late = R.ticket_info(a, [date(2025, 3, 15)], today)  # two months late for 10 Jan 2025: the schedule stays
    assert late.next_due == date(2026, 1, 10)
    b = R.ticket_info(B, [date(2023, 8, 1), date(2025, 6, 1)], today)
    assert b.next_due == date(2027, 9, 5) and not b.due_soon and b.issued_count == 2
    none_yet = R.ticket_info(R.EmpFacts("A", date(2020, 12, 20), True), [], today)
    assert none_yet.next_due == date(2026, 12, 20) and none_yet.due_soon and not none_yet.overdue
    not_eligible = R.ticket_info(R.EmpFacts("A", date(2020, 1, 1), False), [], today)
    assert not not_eligible.eligible and not_eligible.next_due is None


def test_ticket_cycles_never_share_a_cycle() -> None:
    a = R.EmpFacts("A", date(2020, 1, 10), True)
    assert R.ticket_cycles(a, [date(2025, 1, 5), date(2025, 2, 1)], 1) == [5, 6]


def test_ticket_history_marks_early_tickets() -> None:
    rows = R.ticket_history(B, [date(2023, 8, 1), date(2025, 6, 1)])
    assert rows[0].issued_on == date(2025, 6, 1)
    assert rows[0].scheduled == date(2025, 9, 5) and rows[0].early and rows[0].months_early == 3
    assert rows[1].scheduled == date(2023, 9, 5) and rows[1].early
    on_time = R.ticket_history(R.EmpFacts("A", date(2024, 1, 10), True), [date(2025, 1, 12)])
    assert on_time[0].scheduled == date(2025, 1, 10) and not on_time[0].early


@pytest.mark.parametrize(
    ("doc", "days", "level"),
    [
        ("passport", -1, "expired"),
        ("passport", 0, "urgent"),
        ("passport", 15, "urgent"),
        ("passport", 90, "soon"),
        ("passport", 91, "ok"),
        ("emirates_id", 60, "soon"),
        ("emirates_id", 61, "ok"),
        ("visit_visa", 30, "soon"),
        ("visit_visa", 31, "ok"),
    ],
)
def test_document_status(doc: str, days: int, level: str) -> None:
    from datetime import timedelta

    today = date(2026, 11, 27)
    assert R.document_status(doc, today + timedelta(days=days), today) == (days, level)


def test_document_status_none_and_plan() -> None:
    assert R.document_status("passport", None, date(2026, 1, 1)) == (None, "none")
    assert R.next_leave_plan("A", date(2026, 3, 1)) == date(2027, 3, 1)
    assert R.next_leave_plan("B", date(2026, 3, 1)) == date(2028, 3, 1)


def test_rules_config_rejects_bad_values() -> None:
    with pytest.raises(ValidationError):
        R.RulesConfig(categoryA_annualDaysPerYear=-1)
    with pytest.raises(ValidationError):
        R.RulesConfig.model_validate({"unknownField": 1})
    assert R.RulesConfig.model_validate(R.DEFAULT_RULES.model_dump()) == R.DEFAULT_RULES


def test_category_c_works_like_b() -> None:
    c = R.EmpFacts("C", date(2020, 1, 10), ticket_eligible=True)
    b = R.EmpFacts("B", date(2020, 1, 10), ticket_eligible=True)
    today = date(2026, 11, 27)
    assert R.ticket_info(c, [date(2025, 3, 1)], today).next_due == date(2028, 1, 10)  # covers the Jan 2026 cycle
    assert R.annual_period(c, today) == R.annual_period(b, today)
    assert R.annual_entitlement(c, R.annual_period(c, today), today) == 60
    assert R.CATEGORY_LABEL["C"] == "Home Staff"


def test_one_leave_waits_at_a_time() -> None:
    """S, 2026-12-25: nothing new while a leave waits for approval, except sick and emergency leave."""
    waiting = [lv("annual", "2026-09-01", "2026-09-05", "pending", id=1)]

    def check(code: str, start: date, end: date, leaves=waiting):  # type: ignore[no-untyped-def]
        return R.validate_leave(A, code, start, end, leaves, one_at_a_time=True)

    for code in ("annual", "maternity", "other"):
        r = check(code, date(2026, 11, 2), date(2026, 11, 3))
        assert not r.ok and "still waiting for approval: annual leave, 01 Sep 2026 to 05 Sep 2026." in r.errors[0]
    for code in ("sick", "emergency"):
        assert check(code, date(2026, 11, 2), date(2026, 11, 3)).ok
        assert "Overlaps" in check(code, date(2026, 9, 5), date(2026, 9, 6)).errors[0]
    assert len(check("annual", date(2026, 9, 1), date(2026, 9, 5)).errors) == 1  # the same leave is named once
    for done in ("approved", "rejected", "cancelled"):
        leaves = [lv("annual", "2026-09-01", "2026-09-05", done, id=1)]
        assert check("annual", date(2026, 11, 2), date(2026, 11, 3), leaves).ok


def test_annual_leave_within_the_balance() -> None:
    """S, 2026-12-25: refused for employees and heads of department, a warning for HR."""
    used = [lv("annual", "2026-03-01", "2026-03-20", id=1)]  # 20 of 30 days

    def check(start: date, end: date, strict: bool = True, code: str = "annual"):  # type: ignore[no-untyped-def]
        return R.validate_leave(A, code, start, end, used, within_balance=strict)

    assert check(date(2026, 6, 1), date(2026, 6, 10)).ok
    r = check(date(2026, 6, 1), date(2026, 6, 11))
    assert r.errors == ["This leave needs 11 annual days, but only 10 are left for 2026. Choose fewer days, or ask HR."]
    hr = check(date(2026, 6, 1), date(2026, 6, 11), strict=False)
    assert hr.ok and "only 10 are left for 2026" in hr.warnings[0]
    assert check(date(2026, 6, 1), date(2026, 6, 30), code="other").ok
    # over the new year: 10 days from 2026 and 20 from 2027, which has 30
    assert check(date(2026, 12, 22), date(2027, 1, 20)).ok
    assert "for 2027" in check(date(2026, 12, 22), date(2027, 1, 31)).errors[0]
