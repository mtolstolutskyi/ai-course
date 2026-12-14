import calendar
import datetime
import re

MONTHS = {"січня": 1, "лютого": 2, "березня": 3, "квітня": 4, "травня": 5, "червня": 6, "липня": 7,
          "серпня": 8, "вересня": 9, "жовтня": 10, "листопада": 11, "грудня": 12}
WEEKDAYS = {"понеділ": 0, "вівтор": 1, "серед": 2, "четвер": 3, "п'ятниц": 4, "субот": 5, "неділ": 6}
NUMERIC = re.compile(r"(?<!\d)(\d{1,2})\.(\d{1,2})(?:\.(\d{4}|\d{2}))?(?!\d)")
WORDS = re.compile(r"(?<!\d)(\d{1,2})\s+(" + "|".join(MONTHS) + r")(?:\s+(\d{4}))?")
IN_DAYS = re.compile(r"(?:через|протягом)\s+(\d{1,2})\s+д")
APOSTROPHES = re.compile(r"[ʼ’`´]")


def normalize(text: str) -> str:
    return re.sub(r"\s+", " ", APOSTROPHES.sub("'", text.lower())).strip()


def _make(year: int, month: int, day: int) -> datetime.date | None:
    try:
        return datetime.date(year, month, day)
    except ValueError:
        return None


def _with_year(day: int, month: int, year: int | None, posted: datetime.date) -> datetime.date | None:
    if year is not None:
        return _make(year if year > 99 else 2000 + year, month, day)
    candidate = _make(posted.year, month, day)
    if candidate and candidate < posted - datetime.timedelta(days=60):
        candidate = _make(posted.year + 1, month, day)
    return candidate


def explicit_dates(text: str, posted: datetime.date) -> list[tuple[int, datetime.date]]:
    found: list[tuple[int, datetime.date]] = []
    lower = normalize(text)
    for m in NUMERIC.finditer(lower):
        date = _with_year(int(m.group(1)), int(m.group(2)), int(m.group(3)) if m.group(3) else None, posted)
        if date:
            found.append((m.start(), date))
    for m in WORDS.finditer(lower):
        date = _with_year(int(m.group(1)), MONTHS[m.group(2)], int(m.group(3)) if m.group(3) else None, posted)
        if date:
            found.append((m.start(), date))
    return sorted(found)


def resolve(quote: str | None, posted: datetime.date) -> datetime.date | None:
    if not quote:
        return None
    text = normalize(quote)
    dates = explicit_dates(text, posted)
    if dates:
        return dates[-1][1]
    if "післязавтра" in text:
        return posted + datetime.timedelta(days=2)
    if "завтра" in text:
        return posted + datetime.timedelta(days=1)
    m = IN_DAYS.search(text)
    if m:
        return posted + datetime.timedelta(days=int(m.group(1)))
    if re.search(r"(через|протягом) тижн", text):
        return posted + datetime.timedelta(days=7)
    if "кінця тижня" in text:
        return posted + datetime.timedelta(days=6 - posted.weekday())
    if "кінця місяця" in text:
        return posted.replace(day=calendar.monthrange(posted.year, posted.month)[1])
    if "наступн" in text:
        return None
    for stem, weekday in WEEKDAYS.items():
        if stem in text:
            ahead = (weekday - posted.weekday()) % 7 or 7
            return posted + datetime.timedelta(days=ahead)
    return None


def days_left(deadline: datetime.date | None, today: datetime.date | None = None) -> int | None:
    if deadline is None:
        return None
    return (deadline - (today or datetime.date.today())).days
