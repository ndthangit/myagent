"""Small application tools exposed to the Deep Agent."""

from datetime import UTC, datetime
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from langchain_core.tools import tool


@tool
def get_current_time(timezone: str = "UTC") -> str:
    """Return the current ISO-8601 time in an IANA timezone such as Asia/Ho_Chi_Minh."""
    try:
        zone = ZoneInfo(timezone)
    except ZoneInfoNotFoundError:
        return f"Unknown IANA timezone: {timezone}"

    return datetime.now(tz=UTC).astimezone(zone).isoformat()
