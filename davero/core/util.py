import calendar
import datetime as dt


def d(s: str) -> dt.date:
    return dt.date.fromisoformat(s)


def days_between(a: str, b: str) -> int:
    return (d(b) - d(a)).days


def period_end(period: str) -> str:
    y, m = map(int, period.split("-"))
    return f"{period}-{calendar.monthrange(y, m)[1]:02d}"


def period_start(period: str) -> str:
    return f"{period}-01"


def prev_period(period: str) -> str:
    y, m = map(int, period.split("-"))
    y, m = (y - 1, 12) if m == 1 else (y, m - 1)
    return f"{y}-{m:02d}"


def add_days(s: str, n: int) -> str:
    return (d(s) + dt.timedelta(days=n)).isoformat()


def money(x: float) -> str:
    return f"${x:,.2f}" if x >= 0 else f"-${-x:,.2f}"


def pct(a: float, b: float) -> float:
    """Percent change from b to a."""
    return 0.0 if not b else (a - b) / abs(b) * 100
