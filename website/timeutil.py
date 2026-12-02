"""2026-12-C (CR-5): one place that decides the business date and time.

The college works in Philippine time (Asia/Manila, UTC+08:00, no daylight saving). The
Hostinger VPS runs in UTC, so `date.today()` / `datetime.now()` / MySQL `NOW()` returned the
UTC date: between 00:00 and 07:59 Manila time a payment got *yesterday's* date, and a cashier
who picked today's (Manila) date was told "the payment date cannot be in the future".

Every business date (payment date, reversal/revision/waiver/voucher date, "recorded today",
reconciliation day, default report day, date-input defaults) comes from `today_ph()` /
`now_ph()`. Values are NAIVE datetimes in Manila time, because the DATETIME/DATE columns of
the database store local time without a zone.

Display: one date format on receipts and lists, `MM/DD/YYYY` (`fmt_date`, Jinja filter
`ph_date`), the order used on the official receipt form.
"""

import os
from datetime import date, datetime, timedelta, timezone

try:                                       # Python 3.9+; on Windows the `tzdata` package (requirements.txt)
    from zoneinfo import ZoneInfo
    PH_TZ = ZoneInfo(os.getenv('APP_TIMEZONE', 'Asia/Manila'))
except Exception:                          # pragma: no cover - fallback: fixed +08:00 (no DST in PH)
    PH_TZ = timezone(timedelta(hours=8), 'PHT')

DB_TIME_ZONE = os.getenv('DB_TIME_ZONE', '+08:00')   # MySQL session time zone (NOW(), CURDATE())
DISPLAY_DATE = '%m/%d/%Y'
INPUT_DATE = '%Y-%m-%d'                              # <input type="date"> value


def _utc_now():
    """The real clock (UTC). Tests replace this to simulate e.g. 07:30 in Manila = 23:30 UTC the day before."""
    return datetime.now(timezone.utc)


def now_ph():
    """Current Manila date-time, naive (what the DATETIME columns hold)."""
    return _utc_now().astimezone(PH_TZ).replace(tzinfo=None)


def today_ph():
    """Today's date in Manila."""
    return now_ph().date()


def today_input():
    """Today in Manila as the value of an <input type="date">."""
    return today_ph().strftime(INPUT_DATE)


def parse_input_date(value):
    """'YYYY-MM-DD' from a form -> date, or None when empty/invalid."""
    try:
        return datetime.strptime(str(value).strip(), INPUT_DATE).date()
    except (TypeError, ValueError):
        return None


def fmt_date(value, fmt=DISPLAY_DATE):
    """MM/DD/YYYY for a date/datetime/'YYYY-MM-DD' string; '' for None."""
    if value in (None, ''):
        return ''
    if isinstance(value, str):
        parsed = parse_input_date(value[:10])
        if parsed is None:
            return value
        value = parsed
    if isinstance(value, (date, datetime)):
        return value.strftime(fmt)
    return str(value)


def apply_process_timezone():
    """Make the PROCESS local time Manila as well (POSIX only), so every remaining
    `datetime.now()` / `date.today()` in older code (audit timestamps, file names) agrees with
    `now_ph()`. Windows development machines are normally already in Manila time."""
    import time
    name = os.getenv('APP_TIMEZONE', 'Asia/Manila')
    if hasattr(time, 'tzset'):
        os.environ['TZ'] = name
        time.tzset()
    return name


def init_app(app):
    app.jinja_env.filters['ph_date'] = fmt_date
    app.jinja_env.globals['today_ph'] = today_ph
