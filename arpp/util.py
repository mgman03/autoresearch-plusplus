"""Small helpers shared by every module."""
import datetime as dt
import re


class Fail(Exception):
    """A user-facing error: printed as `arpp: <message>`, exit status 1."""


def now():
    return dt.datetime.now(dt.timezone.utc)


def iso(t=None):
    return (t or now()).isoformat(timespec="seconds")


def parse_iso(s):
    return dt.datetime.fromisoformat(s)


def minutes_ago(minutes):
    return now() - dt.timedelta(minutes=minutes)


def fmt(x, pct=False):
    if x is None:
        return "-"
    return f"{x:+.2%}" if pct else f"{x:.6g}"


def slug(name):
    """A file-name-safe version of an id."""
    return re.sub(r"[^A-Za-z0-9._-]+", "_", name)


def name_key(name):
    """Normalised form used to spot near-duplicate area and tag names."""
    return re.sub(r"[^a-z0-9]", "", name.lower())
