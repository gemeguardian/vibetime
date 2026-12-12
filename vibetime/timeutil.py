"""Time ranges in the user's timezone and human-readable durations."""
from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

RANGES = ("today", "yesterday", "this_week", "last_week", "last_7_days", "last_14_days",
          "last_30_days", "this_month", "last_month", "last_90_days", "last_6_months",
          "this_year", "last_year", "all_time")


class RangeError(ValueError):
    pass


def get_tz(name: str) -> ZoneInfo:
    try:
        return ZoneInfo(name)
    except (ZoneInfoNotFoundError, ValueError) as e:
        raise RangeError(f"unknown timezone: {name}") from e


@dataclass
class TimeRange:
    name: str
    start: date          # inclusive, local date
    end: date            # inclusive, local date
    tz: ZoneInfo

    @property
    def start_ms(self) -> int:
        return day_start_ms(self.start, self.tz)

    @property
    def end_ms(self) -> int:
        return day_start_ms(self.end + timedelta(days=1), self.tz)

    @property
    def days(self) -> int:
        return (self.end - self.start).days + 1

    def as_dict(self) -> dict:
        return {"range": self.name, "start": self.start.isoformat(), "end": self.end.isoformat(),
                "timezone": str(self.tz.key), "days": self.days,
                "start_ms": self.start_ms, "end_ms": self.end_ms}


def day_start_ms(d: date, tz: ZoneInfo) -> int:
    return int(datetime.combine(d, time.min, tzinfo=tz).timestamp() * 1000)


def local_date(ts_ms: int, tz: ZoneInfo) -> date:
    return datetime.fromtimestamp(ts_ms / 1000, tz).date()


def today(tz: ZoneInfo) -> date:
    return datetime.now(tz).date()


def parse_date(value: str) -> date:
    try:
        return date.fromisoformat(value)
    except ValueError as e:
        raise RangeError(f"bad date '{value}', expected YYYY-MM-DD") from e


def resolve_range(name: str | None, tz: ZoneInfo, start: str | None = None, end: str | None = None,
                  first_activity: date | Callable[[], date | None] | None = None) -> TimeRange:
    """Look up the first activity only when it actually sets the range's left edge."""
    t = today(tz)

    def first_day() -> date:
        return (first_activity() if callable(first_activity) else first_activity) or t

    if start or end:
        s = parse_date(start) if start else first_day()
        e = parse_date(end) if end else t
        if e < s:
            raise RangeError("end is before start")
        if (e - s).days > 366 * 20:
            raise RangeError("range too large")
        return TimeRange("custom", s, e, tz)
    name = (name or "today").lower().replace("-", "_").replace(" ", "_")
    if name == "today":
        return TimeRange(name, t, t, tz)
    if name == "yesterday":
        y = t - timedelta(days=1)
        return TimeRange(name, y, y, tz)
    if name == "this_week":
        return TimeRange(name, t - timedelta(days=t.weekday()), t, tz)
    if name == "last_week":
        s = t - timedelta(days=t.weekday() + 7)
        return TimeRange(name, s, s + timedelta(days=6), tz)
    if name.startswith("last_") and name.endswith("_days"):
        try:
            n = int(name[5:-5])
        except ValueError as e:
            raise RangeError(f"unknown range: {name}") from e
        if not 1 <= n <= 3660:
            raise RangeError("days must be between 1 and 3660")
        return TimeRange(name, t - timedelta(days=n - 1), t, tz)
    if name == "this_month":
        return TimeRange(name, t.replace(day=1), t, tz)
    if name == "last_month":
        e = t.replace(day=1) - timedelta(days=1)
        return TimeRange(name, e.replace(day=1), e, tz)
    if name == "last_6_months":
        return TimeRange(name, t - timedelta(days=182), t, tz)
    if name == "this_year":
        return TimeRange(name, t.replace(month=1, day=1), t, tz)
    if name == "last_year":
        return TimeRange(name, t - timedelta(days=364), t, tz)
    if name == "all_time":
        return TimeRange(name, first_day(), t, tz)
    raise RangeError(f"unknown range '{name}'. Use one of: {', '.join(RANGES)} or last_N_days")


def _plural_en(n: int, word: str) -> str:
    return f"{n} {word}{'' if n == 1 else 's'}"


def _plural_ru(n: int, forms: tuple[str, str, str]) -> str:
    n10, n100 = n % 10, n % 100
    if n10 == 1 and n100 != 11:
        f = forms[0]
    elif 2 <= n10 <= 4 and not 12 <= n100 <= 14:
        f = forms[1]
    else:
        f = forms[2]
    return f"{n} {f}"


def humanize(seconds: float, lang: str = "en") -> str:
    total_min = int(seconds // 60)
    h, m = divmod(total_min, 60)
    if lang == "ru":
        if h == 0 and m == 0:
            return "0 минут" if seconds < 1 else f"{int(seconds)} сек"
        parts = []
        if h:
            parts.append(_plural_ru(h, ("час", "часа", "часов")))
        if m:
            parts.append(_plural_ru(m, ("минута", "минуты", "минут")))
        return " ".join(parts)
    if h == 0 and m == 0:
        return "0 mins" if seconds < 1 else _plural_en(int(seconds), "sec")
    parts = []
    if h:
        parts.append(_plural_en(h, "hr"))
    if m:
        parts.append(_plural_en(m, "min"))
    return " ".join(parts)


def duration_obj(seconds: float, lang: str = "en") -> dict:
    seconds = max(0.0, float(seconds))
    total_min = int(seconds // 60)
    h, m = divmod(total_min, 60)
    return {
        "total_seconds": round(seconds, 1),
        "hours": h,
        "minutes": m,
        "digital": f"{h}:{m:02d}",
        "text": humanize(seconds, lang),
    }
