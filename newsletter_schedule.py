from datetime import datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError


def local_datetime_to_utc(value, timezone_name):
    try:
        zone = ZoneInfo(timezone_name)
    except (ValueError, ZoneInfoNotFoundError) as error:
        raise ValueError("Choose a valid timezone.") from error

    local_value = value.replace(tzinfo=zone, fold=0)
    if local_value.astimezone(timezone.utc).astimezone(zone).replace(tzinfo=None) != value:
        raise ValueError("That local time does not exist because of a daylight-saving transition.")
    return local_value.astimezone(timezone.utc).replace(tzinfo=None)


def next_recurring_send(schedule_type, timezone_name, schedule_day, schedule_time, after):
    try:
        zone = ZoneInfo(timezone_name)
    except (ValueError, ZoneInfoNotFoundError) as error:
        raise ValueError("Choose a valid timezone.") from error

    if after.tzinfo is None:
        after = after.replace(tzinfo=timezone.utc)
    after = after.astimezone(timezone.utc)
    local_after = after.astimezone(zone)
    local_time = time.fromisoformat(schedule_time)

    if schedule_type == "weekly":
        if not 0 <= schedule_day <= 6:
            raise ValueError("Choose a valid day of the week.")
        for offset in range(15):
            candidate_date = local_after.date() + timedelta(days=offset)
            if candidate_date.weekday() != schedule_day:
                continue
            candidate = datetime.combine(candidate_date, local_time)
            try:
                candidate_utc = local_datetime_to_utc(candidate, timezone_name).replace(tzinfo=timezone.utc)
            except ValueError:
                continue
            if candidate_utc > after:
                return candidate_utc.replace(tzinfo=None)
    elif schedule_type == "monthly":
        if not 1 <= schedule_day <= 28:
            raise ValueError("Choose a day of the month from 1 to 28.")
        year, month = local_after.year, local_after.month
        for _ in range(14):
            candidate_date = datetime(year, month, schedule_day).date()
            candidate = datetime.combine(candidate_date, local_time)
            try:
                candidate_utc = local_datetime_to_utc(candidate, timezone_name).replace(tzinfo=timezone.utc)
            except ValueError:
                month += 1
                if month == 13:
                    year += 1
                    month = 1
                continue
            if candidate_utc > after:
                return candidate_utc.replace(tzinfo=None)
            month += 1
            if month == 13:
                year += 1
                month = 1
    else:
        raise ValueError("Choose a valid newsletter schedule.")

    raise ValueError("Could not calculate the next newsletter send time.")
