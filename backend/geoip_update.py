"""Keeps the map's location database (geo.py) without anyone having to run or
schedule anything: DB-IP's free "IP to City Lite", a new file each month.

The server fetches it when it has no database at all, then looks daily for a
newer month's file. It only ever refreshes its own copy in backend/geoip/: a
database that comes from elsewhere (WYRMWATCH_GEOIP, CrowdSec's GeoLite2) is left
in charge. Downloading sends no address that the dashboard knows about; db-ip.com
sees only that this server asked for the file.

WYRMWATCH_GEOIP_DOWNLOAD=off stops it, for a server with no way out or an owner
who would rather not have it contact anyone.
"""

import datetime
import glob
import gzip
import os
import urllib.error
import urllib.request
from typing import Optional

import geo
from envvars import env

URL = "https://download.db-ip.com/free/{name}.gz"
FIRST_CHECK = 20            # seconds after start
CHECK_EVERY = 24 * 3600
RETRY_AFTER = 3600          # after a failed download
MAX_SIZE = 600 * 1024 * 1024   # unpacked; the city file is well under half of this
CHUNK = 1024 * 1024


def enabled() -> bool:
    return env("GEOIP_DOWNLOAD", "").strip().lower() not in ("off", "no", "false", "0")


def month_names(kind: str, today: datetime.date) -> list:
    """This month's file name, then last month's (this one may not be out yet)."""
    first = today.replace(day=1)
    return [f"dbip-{kind}-lite-{day:%Y-%m}.mmdb" for day in (first, first - datetime.timedelta(days=1))]


def _fetch(name: str, directory: str, opener):
    """Download and unpack one file; it appears under its name only once whole and readable."""
    part = os.path.join(directory, name + ".part")
    request = urllib.request.Request(URL.format(name=name), headers={"User-Agent": "homelab-dashboard"})
    try:
        with opener(request, timeout=60) as response, gzip.GzipFile(fileobj=response) as packed, \
                open(part, "wb") as out:
            size = 0
            while chunk := packed.read(CHUNK):   # a cut-off or damaged download raises here
                size += len(chunk)
                if size > MAX_SIZE:
                    raise OSError(f"{name} is larger than {MAX_SIZE} bytes unpacked")
                out.write(chunk)
        geo.maxminddb.open_database(part).close()   # raises unless it really is a database
        os.chmod(part, 0o644)
        os.replace(part, os.path.join(directory, name))
    finally:
        if os.path.exists(part):
            os.remove(part)


def update(directory: str, today: Optional[datetime.date] = None, opener=urllib.request.urlopen) -> Optional[str]:
    """Fetch a newer file than the one in `directory`, if DB-IP has one. Returns
    its name, or None when what is there is the newest; raises if it fails."""
    today = today or datetime.datetime.now(datetime.timezone.utc).date()
    os.makedirs(directory, exist_ok=True)

    def files(kind):
        return sorted(os.path.basename(p) for p in glob.glob(os.path.join(directory, f"dbip-{kind}-lite-*.mmdb")))

    # Someone who fetched the small country-only file keeps getting that one.
    kind = "country" if files("country") and not files("city") else "city"
    have = files(kind)
    error = None
    for name in month_names(kind, today):
        if have and have[-1] >= name:
            return None
        try:
            _fetch(name, directory, opener)
        except urllib.error.HTTPError as e:
            if e.code != 404:
                raise
            error = e
            continue
        for old in have:
            try:
                os.remove(os.path.join(directory, old))
            except OSError:      # still open (Windows): the next new file removes it
                pass
        return name
    raise error


def check(locator: geo.Locator, directory: str = geo.LOCAL_DIR, today: Optional[datetime.date] = None,
          opener=urllib.request.urlopen) -> Optional[str]:
    """One scheduled look: fetch if the map has no database or runs on our own older copy."""
    if not enabled() or geo.maxminddb is None:
        return None
    info = locator.info()
    if info and os.path.dirname(os.path.abspath(info["path"])) != os.path.abspath(directory):
        return None
    saved = update(directory, today, opener)
    if saved:
        locator.refresh()
    return saved
