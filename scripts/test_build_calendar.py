"""python -m pytest scripts  (сеть не нужна)"""
import datetime as dt
import json
import pathlib

import pytest

import build_calendar as b

TEXT = """2026-2027 Academic Year Schedule
Schedule Academic Affairs
07.09.2026 (Mon) 2026-2027 Fall Semester Begins
18.09 (Fri) Last day to apply to add/drop/change courses
02.10 (Fri)
Semester 1/4 (4th week)
Last day for leave of absence request
26.10 (Mon) \ufffd 30.10 (Fri) Midterm Exams week
14.12 (Mon) \u2013 18.12 (Fri) Final Exams week
21.12 (Mon) - 25.12 (Fri) Make-up Class Week
25.12.2026 (Fri) 2026-2027 Fall Semester Ends
28.12 (Mon) - 01.01.2027 (Fri)
2nd Lecture Survey
11.01 (Mon) 2026-2027 Winter Semester Begins
29.01 (Fri) 2026-2027 Winter Semester Ends
15.02.2027 (Mon) 2026-2027 Spring Semester Begins
05.04 (Mon) \ufffd 09.04 (Fri) Midterm Exams week
24.05 (Mon) \ufffd 28.05 (Fri) Final Exams week
31.05 (Mon) \ufffd 04.06 (Fri) Make-up Class Week
04.06(Fri) 2026-2027 Spring Semester Ends
07.06 (Mon) \ufffd 11.06.2026 (Fri)
2nd Lecture Survey
21.06 (Mon) 2026-2027 Summer Semester Begins
09.07 (Fri) 2026-2027 Summer Semester Ends
"""
PAGE = """<a href="//inha.uz/a/2026-2027-academic-calendar-2.pdf">2026-2027 Academic calendar (pdf)</a>
<a href="//inha.uz/a/f.pdf">2026-2027 Academic calendar_Foundation (pdf)</a>"""
NOW = dt.datetime(2026, 12, 23, 2, 0, tzinfo=dt.timezone.utc)
OLD = json.loads((pathlib.Path(__file__).parent.parent / "calendar.json").read_text("utf-8"))
NONE: dict = json.loads((pathlib.Path(__file__).parent.parent / "override.json").read_text("utf-8"))


def getter(page=PAGE, text=TEXT, timetables=()):
    def get(url, data=None):
        if url == b.PAGE:
            return page.encode()
        if url == b.EDUPAGE:
            return json.dumps({"r": {"regular": {"timetables": list(timetables)}}}).encode()
        return text.encode()

    return get


@pytest.fixture(autouse=True)
def plain_text(monkeypatch):
    monkeypatch.setattr(b, "pdf_text", lambda data: data.decode())


def term(c, name):
    return next(t for t in c["terms"] if f"{t['id']}-{t['from'][:4]}" == name)


def test_reads_every_term_and_week():
    c = b.parse(TEXT)
    assert [(t["id"], t["from"], t["to"]) for t in c["terms"]] == [
        ("fall", "2026-09-07", "2026-12-25"), ("winter", "2027-01-11", "2027-01-29"),
        ("spring", "2027-02-15", "2027-06-04"), ("summer", "2027-06-21", "2027-07-09")]
    assert [p["kind"] for p in c["periods"]] == ["midterm", "final", "makeup"] * 2


def test_wrong_weekday_or_missing_term_is_an_error():
    with pytest.raises(b.CalendarError):
        b.parse(TEXT.replace("15.02.2027 (Mon)", "16.02.2027 (Mon)"))
    with pytest.raises(b.CalendarError):
        b.parse(TEXT.replace("Spring Semester Ends", "Spring ends"))
    with pytest.raises(b.CalendarError):
        b.parse("404 Not Found")


def test_unchanged_calendar_keeps_its_date():
    first, problems = b.build(OLD, NONE, NOW, getter())
    assert problems == []
    again, _ = b.build(first, NONE, NOW + dt.timedelta(days=1), getter())
    assert again == first


def test_owner_edits_win_and_can_be_undone():
    c, problems = b.build(OLD, {"terms": {"spring-2027": {"from": "2027-02-22"}}, "classes": {"final": True},
                                "daysOff": [{"from": "2027-03-08", "name": {"ru": "8 марта"}}]}, NOW, getter())
    assert problems == [] and term(c, "spring-2027")["from"] == "2027-02-22"
    assert [p["classes"] for p in c["periods"] if p["kind"] == "final"] == [True, True]
    assert c["daysOff"] == [{"from": "2027-03-08", "to": "2027-03-08", "name": {"ru": "8 марта"}}]
    assert c["updated"] > OLD["updated"]
    # Правку убрали в день, когда inha.uz не отвечает: возвращается дата из PDF, а не застревает правка.
    back, problems = b.build(c, NONE, NOW, getter(page="<html></html>"))
    assert term(back, "spring-2027")["from"] == "2027-02-15" and len(problems) == 1


@pytest.mark.parametrize("override", [
    {"terms": {"spring-2028": {"from": "2028-02-22"}}}, {"terms": {"spring-2027": {"from": "22.02.2027"}}},
    {"terms": {"spring-2027": {"start": "2027-02-22"}}}, {"terms": {"spring-2027": {"from": "2026-12-01"}}},
    {"daysOff": [{"name": {"ru": "?"}}]}, {"notices": [{"text": "просто строка"}]}])
def test_bad_override_changes_nothing(override):
    c, problems = b.build(OLD, override, NOW, getter())
    assert c == OLD and len(problems) == 1 and "override.json" in problems[0]


def test_site_is_down_or_changed():
    def down(url, data=None):
        raise OSError("timeout")

    c, problems = b.build(OLD, NONE, NOW, down)
    assert c["terms"] == OLD["terms"] and "не прочитан" in problems[0]
    assert len(b.build(OLD, NONE, NOW, getter(text="new design"))[1]) == 1


def test_edupage_starts_on_another_day():
    late = {"text": "Spring_2027", "datefrom": "2027-02-22"}
    _, problems = b.build(OLD, NONE, NOW, getter(timetables=[late, {"text": "Fall", "datefrom": "2026-09-07"}]))
    assert len(problems) == 1 and "22.02.2027" in problems[0]
    assert b.build(OLD, NONE, NOW, getter(timetables=[{"text": "ok", "datefrom": "2027-02-15"}]))[1] == []


def test_picks_the_right_pdf():
    assert b.find_pdfs(PAGE) == {2026: "https://inha.uz/a/2026-2027-academic-calendar-2.pdf"}
