"""Print publication decisions for the Shanghai scan date or a supplied ISO date."""
import calendar
import json
import sys
from datetime import date, datetime
from zoneinfo import ZoneInfo


def plan(day):
    last = calendar.monthrange(day.year, day.month)[1]
    return {
        "date": day.isoformat(),
        "scan": True,
        "edition": day.weekday() in (0, 3),
        "monthly": day.strftime("%Y-%m") if day.day == last else None,
    }


if __name__ == "__main__":
    today = datetime.now(ZoneInfo("Asia/Shanghai")).date()
    print(json.dumps(plan(date.fromisoformat(sys.argv[1]) if sys.argv[1:] else today)))
