"""Собирает calendar.json для приложения eClass INHA.

1. Находит на inha.uz последний PDF «Academic calendar» и достаёт из него семестры, экзамены и отработки.
2. Проверяет даты: день недели в скобках, порядок и длину семестров. Не сошлось - calendar.json не меняется.
3. Накладывает ручные правки из override.json: они главнее.
4. Сверяет начало семестра с расписанием EduPage.

Всё подозрительное пишется в problems.md; из него workflow заводит issue, и GitHub присылает письмо.
"""
from __future__ import annotations

import datetime as dt
import html
import io
import json
import pathlib
import re
import sys
import urllib.parse
import urllib.request

PAGE = "https://inha.uz/undergraduate/academic-calendar/"
EDUPAGE = "https://iut.edupage.org/timetable/server/ttviewer.js?__func=getTTViewerData"
ROOT = pathlib.Path(__file__).resolve().parent.parent
DAYS = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"]
KINDS = {"midterm": r"Mid-?\s*term Exams? week", "final": r"Final Exams? week", "makeup": r"Make-?\s*up Class Week"}
LENGTH = {"fall": (60, 200), "spring": (60, 200), "winter": (7, 80), "summer": (7, 80)}


class CalendarError(Exception):
    pass


def fetch(url: str, data: bytes | None = None) -> bytes:
    headers = {"User-Agent": "Mozilla/5.0 (academic calendar check)"}
    if data:
        headers["Content-Type"] = "application/json"
    with urllib.request.urlopen(urllib.request.Request(url, data=data, headers=headers), timeout=60) as r:
        return r.read()


def find_pdfs(page: str) -> dict[int, str]:
    """Первый год («2026-2027» -> 2026) -> ссылка на PDF; календарь Foundation - не наш."""
    found: dict[int, str] = {}
    for href, label in re.findall(r'<a[^>]+href="([^"]+)"[^>]*>(.*?)</a>', page, re.S):
        text = html.unescape(re.sub(r"<[^>]+>|\s+", " ", label)).strip()
        m = re.search(r"(20\d\d)\s*-\s*(20\d\d)\s+Academic calendar", text, re.I)
        if not m or "foundation" in text.lower() or ".pdf" not in href.lower() or int(m[2]) != int(m[1]) + 1:
            continue
        found.setdefault(int(m[1]), urllib.parse.urljoin(PAGE, html.unescape(href)))
    return found


def pdf_text(data: bytes) -> str:
    from pypdf import PdfReader

    return "\n".join(page.extract_text() for page in PdfReader(io.BytesIO(data)).pages)


def parse(text: str) -> dict:
    """Текст PDF -> {"terms": [...], "periods": [...]}; непонятное - CalendarError."""
    head = re.search(r"(20\d\d)\s*-\s*(20\d\d)\s+Academic Year", text)
    if not head or int(head[2]) != int(head[1]) + 1:
        raise CalendarError("нет заголовка «20xx-20xx Academic Year»")
    first = int(head[1])
    one = r"(\d{1,2})\.(\d{1,2})(?:\.(\d{4}))?\s*\((Mon|Tue|Wed|Thu|Fri|Sat|Sun)\)"

    def day(d: str, m: str, year: str | None, weekday: str) -> dt.date:
        # Год берём из учебного года, а не из PDF: там бывают опечатки («11.06.2026» вместо 2027). Судья - день недели.
        value = dt.date(first if int(m) >= 8 else first + 1, int(m), int(d))
        if DAYS[value.weekday()] != weekday:
            raise CalendarError(f"{value:%d.%m.%Y} - это {DAYS[value.weekday()]}, а в PDF {weekday}")
        return value

    marks = list(re.finditer(one + r"(?:\s*[^\w\s(]\s*" + one + ")?", text))
    begins: dict[str, dt.date] = {}
    ends: dict[str, dt.date] = {}
    periods = []
    for i, m in enumerate(marks):
        note = re.sub(r"\s+", " ", text[m.end(): marks[i + 1].start() if i + 1 < len(marks) else len(text)])
        start = day(*m.group(1, 2, 3, 4))
        end = day(*m.group(5, 6, 7, 8)) if m[5] else start
        if end < start:
            raise CalendarError(f"конец раньше начала: {m[0]}")
        if t := re.search(r"(Fall|Winter|Spring|Summer) Semester (Begins|Ends)", note, re.I):
            target = begins if t[2].lower() == "begins" else ends
            if t[1].lower() in target:
                raise CalendarError(f"{t[0]} встречается дважды")
            target[t[1].lower()] = start
        for kind, pattern in KINDS.items():
            if re.search(pattern, note, re.I):
                periods.append({"kind": kind, "from": start.isoformat(), "to": end.isoformat()})
    if not {"fall", "spring"} <= begins.keys() or begins.keys() != ends.keys():
        raise CalendarError(f"семестры не сошлись: начала {sorted(begins)}, концы {sorted(ends)}")
    terms = [{"id": k, "from": begins[k].isoformat(), "to": ends[k].isoformat()} for k in begins]
    result = {"terms": sorted(terms, key=lambda t: t["from"]), "periods": sorted(periods, key=lambda p: p["from"])}
    check(result)
    return result


def check(c: dict) -> None:
    """Те же требования, что у приложения (AcademicCalendar.problem): файл, который оно отвергнет, не публикуем."""
    date = dt.date.fromisoformat
    previous = None
    if not c["terms"]:
        raise CalendarError("нет семестров")
    for t in c["terms"]:
        low, high = LENGTH[t["id"]]
        days = (date(t["to"]) - date(t["from"])).days
        if not low <= days <= high:
            raise CalendarError(f"{t['id']} {t['from']}: длина {days} дней")
        if previous and date(t["from"]) <= date(previous["to"]):
            raise CalendarError(f"{t['id']} {t['from']} начинается раньше, чем кончился {previous['id']}")
        previous = t
    for p in c["periods"]:
        if date(p["to"]) < date(p["from"]):
            raise CalendarError(f"{p['kind']} {p['from']}: конец раньше начала")
    for d in c.get("daysOff", []):
        if date(d.get("to") or d["from"]) < date(d["from"]):
            raise CalendarError(f"выходной {d['from']}: конец раньше начала")
    for n in c.get("notices", []):
        if not isinstance(n.get("text"), dict) or not all(isinstance(v, str) for v in n["text"].values()):
            raise CalendarError('объявление: нужен текст по языкам, например {"ru": "..."}')
        for key in ("from", "to"):
            if n.get(key):
                date(n[key])


def merge(years: list[dict]) -> dict:
    return {
        "terms": sorted((t for y in years for t in y["terms"]), key=lambda t: t["from"]),
        "periods": sorted((p for y in years for p in y["periods"]), key=lambda p: p["from"]),
    }


def apply_override(c: dict, override: dict) -> dict:
    known = {f"{t['id']}-{t['from'][:4]}": t for t in c["terms"]}
    for name, change in override.get("terms", {}).items():
        if name not in known:
            raise CalendarError(f"override.json: нет семестра «{name}», есть {', '.join(known)}")
        if extra := set(change) - {"from", "to"}:
            raise CalendarError(f"override.json: у семестра меняются только from и to, а не {', '.join(sorted(extra))}")
        known[name].update(change)
    for p in c["periods"]:
        p["classes"] = bool(override.get("classes", {}).get(p["kind"], True))
    days_off = [{"from": d["from"], "to": d.get("to") or d["from"], "name": d.get("name", {})} for d in override.get("daysOff", [])]
    notices = [{"text": n["text"], "from": n.get("from", ""), "to": n.get("to", "")} for n in override.get("notices", [])]
    result = {"terms": c["terms"], "periods": c["periods"], "daysOff": days_off, "notices": notices}
    check(result)
    return result


def edupage_mismatch(c: dict, timetables: list[dict], today: dt.date) -> list[str]:
    """Расписание EduPage начинается не тогда, когда семестр: либо семестр перенесли, либо календарь устарел."""
    notes = []
    for t in timetables:
        try:
            start = dt.date.fromisoformat(t.get("datefrom") or "")
        except ValueError:
            continue
        if t.get("hidden") or start < today - dt.timedelta(days=30):
            continue
        near = min(c["terms"], key=lambda x: abs((dt.date.fromisoformat(x["from"]) - start).days))
        gap = abs((dt.date.fromisoformat(near["from"]) - start).days)
        if 3 < gap <= 45:
            notes.append(
                f"EduPage: «{t.get('text')}» начинается {start:%d.%m.%Y}, а в календаре {near['id']} с "
                f"{dt.date.fromisoformat(near['from']):%d.%m.%Y}. Если прав EduPage, впишите дату в override.json."
            )
    return notes


def dump(c: dict) -> str:
    lines = []
    for key, value in c.items():
        if isinstance(value, list) and value:
            rows = ",\n".join("    " + json.dumps(v, ensure_ascii=False) for v in value)
            lines.append(f'  "{key}": [\n{rows}\n  ]')
        else:
            lines.append(f'  "{key}": {json.dumps(value, ensure_ascii=False)}')
    return "{\n" + ",\n".join(lines) + "\n}\n"


def build(old: dict, override: dict, now: dt.datetime, get=fetch) -> tuple[dict, list[str]]:
    """Новый calendar.json и список замечаний. Ошибка в PDF или правках - остаётся [old]."""
    today = now.date()
    problems: list[str] = []
    source = old.get("source", "")
    try:
        pdfs = find_pdfs(get(PAGE).decode("utf-8", "replace"))
        if not pdfs:
            raise CalendarError("на странице inha.uz нет ссылок на календарь")
        newest = max(pdfs)
        years = [parse(pdf_text(get(pdfs[newest])))]
        source = pdfs[newest]
        if newest - 1 in pdfs:
            # Новый календарь выкладывают до конца старого года: пока тот идёт, нужны оба.
            before = parse(pdf_text(get(pdfs[newest - 1])))
            if dt.date.fromisoformat(before["terms"][-1]["to"]) >= today:
                years.append(before)
        base = merge(years)
    except Exception as e:  # сеть, вёрстка, опечатка: даты остаются прежними, правки владельца всё равно применяем
        problems.append(f"Календарь inha.uz не прочитан: {e}. Даты семестров остались прежними.")
        base = {"terms": [dict(t) for t in old.get("base", {}).get("terms", old["terms"])],
                "periods": [{k: p[k] for k in ("kind", "from", "to")} for p in old.get("base", {}).get("periods", old["periods"])]}
    keep = {"terms": [dict(t) for t in base["terms"]], "periods": [dict(p) for p in base["periods"]]}
    try:
        body = apply_override(base, override)
    except (CalendarError, KeyError, TypeError, ValueError, AttributeError) as e:
        problems.append(f"override.json не применён: {e}. Календарь не изменился.")
        return old, problems
    try:
        answer = json.loads(get(EDUPAGE, json.dumps({"__args": [None, today.year if today.month >= 8 else today.year - 1], "__gsh": "00000000"}).encode()))
        problems += edupage_mismatch(body, answer["r"]["regular"]["timetables"], today)
    except Exception as e:  # EduPage - только сверка, без него календарь верен; в issue это не нужно
        print(f"EduPage не ответил: {e}", file=sys.stderr)

    new = {"schema": 1, "updated": old.get("updated", ""), "checked": f"{today:%Y-%m}", "source": source, **body, "base": keep}
    if any(new[k] != old.get(k) for k in ("terms", "periods", "daysOff", "notices")):
        new["updated"] = f"{now:%Y-%m-%dT%H:%M:%SZ}"
    return new, problems


def main() -> int:
    path = ROOT / "calendar.json"
    old = json.loads(path.read_text("utf-8"))
    try:
        override = json.loads((ROOT / "override.json").read_text("utf-8"))
        new, problems = build(old, override, dt.datetime.now(dt.timezone.utc))
    except json.JSONDecodeError as e:
        new, problems = old, [f"override.json: ошибка в записи, строка {e.lineno}: {e.msg}. Календарь не изменился."]
    if new != old:
        path.write_text(dump(new), "utf-8", newline="\n")
        print("calendar.json обновлён")
    (ROOT / "problems.md").write_text("\n".join(f"- {p}" for p in problems), "utf-8")
    for p in problems:
        print(f"::warning::{p}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
