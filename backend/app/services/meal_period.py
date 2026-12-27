"""IST meal periods and search terms."""

from datetime import datetime
from zoneinfo import ZoneInfo

IST = ZoneInfo("Asia/Kolkata")
_MEALS = (
    (5, "late-night", ("sandwich", "fried rice", "soup")),
    (11, "breakfast", ("idli", "dosa", "poha")),
    (16, "lunch", ("thali", "biryani", "pulao")),
    (19, "evening snacks", ("samosa", "chaat", "pakora")),
    (23, "dinner", ("paneer", "biryani", "dal")),
    (24, "late-night", ("sandwich", "fried rice", "soup")),
)


def meal_period(instant: datetime) -> tuple[str, tuple[str, ...]]:
    if instant.utcoffset() is None:
        raise ValueError("An aware timestamp is required")
    hour = instant.astimezone(IST).hour
    return next((label, terms) for end, label, terms in _MEALS if hour < end)
