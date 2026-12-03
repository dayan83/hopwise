"""Static GTFS time conversion only; never a source of invented scheduled baselines."""

from datetime import date, datetime, time, timedelta, timezone
import re
from zoneinfo import ZoneInfo


def service_time_utc(service_date, value, agency_timezone="Australia/Melbourne"):
    if type(service_date) is not date or not re.fullmatch(r"[0-9]{1,3}:[0-5][0-9]:[0-5][0-9]", value):
        raise ValueError("Invalid GTFS service time")
    hours, minutes, seconds = map(int, value.split(":"))
    noon = datetime.combine(service_date, time(12), ZoneInfo(agency_timezone)).astimezone(timezone.utc)
    # GTFS defines elapsed time from local noon minus 12 hours, including DST days.
    return noon - timedelta(hours=12) + timedelta(hours=hours, minutes=minutes, seconds=seconds)
