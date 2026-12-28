"""Timezone checks shared by the launcher and gateway."""
from datetime import datetime, timedelta, timezone
from functools import lru_cache
from pathlib import Path
import re
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

ROOT = Path('/usr/share/zoneinfo')


def validate_tz(value):
    try:
        if not re.fullmatch(r'[A-Za-z0-9_+-]+(?:/[A-Za-z0-9_+-]+)*', value):
            raise ValueError
        path = (ROOT / value).resolve(strict=True)
        if not path.is_relative_to(ROOT) or not path.is_file():
            raise ValueError
        return ZoneInfo(value)
    except (OSError, ValueError, ZoneInfoNotFoundError, RuntimeError):
        raise ValueError('TZ must name a valid IANA time zone under /usr/share/zoneinfo') from None


@lru_cache
def zone_countries():
    countries = {}
    for table in ('zone.tab', 'zone1970.tab'):
        for line in (ROOT / table).read_text().splitlines():
            if line and not line.startswith('#'):
                codes, _, zone, *_ = line.split()
                countries.setdefault(zone, codes.split(','))
    # Some distributions install hard links. Preserve explicit zone.tab entries.
    links = ROOT / 'tzdata.zi'
    if links.exists():
        for line in links.read_text().splitlines():
            if line.startswith('L '):
                _, target, alias = line.split()[:3]
                if target in countries:
                    countries.setdefault(alias, countries[target])
    return countries


def countries_for(zone):
    validate_tz(zone)
    countries = zone_countries()
    if zone in countries:
        return countries[zone]
    canonical = (ROOT / zone).resolve().relative_to(ROOT)
    return countries.get(str(canonical), [])


def timezones_match(configured, country, detected):
    if not configured or country not in countries_for(configured) or country not in countries_for(detected):
        return False
    return same_schedule(configured, detected, datetime.now(timezone.utc).year)


@lru_cache(maxsize=128)
def same_schedule(configured, detected, year):
    first, second = ZoneInfo(configured), ZoneInfo(detected)
    if first == second:
        return True
    instant = datetime(year, 1, 1, tzinfo=timezone.utc)
    while instant.year == year:
        a, b = instant.astimezone(first), instant.astimezone(second)
        if a.utcoffset() != b.utcoffset() or a.dst() != b.dst():
            return False
        instant += timedelta(hours=1)
    return True
