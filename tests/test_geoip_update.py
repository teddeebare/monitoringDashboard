"""The server fetching and refreshing the map's location database by itself."""

import asyncio
import datetime
import gzip
import io
import os
import urllib.error

import pytest

import geo
import geoip_update
import main
from test_geo import build

TODAY = datetime.date(2026, 3, 17)
NOW, BEFORE = "dbip-city-lite-2026-03.mmdb", "dbip-city-lite-2026-02.mmdb"


class Site:
    """Stands in for download.db-ip.com: `files` maps a name to the bytes of its .gz."""

    def __init__(self, files=None):
        self.files, self.asked = files or {}, []

    def __call__(self, request, timeout):
        name = request.full_url.rsplit("/", 1)[1][:-len(".gz")]
        self.asked.append(name)
        if name not in self.files:
            raise urllib.error.HTTPError(request.full_url, 404, "Not Found", {}, None)
        return io.BytesIO(self.files[name])


@pytest.fixture(autouse=True)
def downloads_on(monkeypatch):
    monkeypatch.delenv("HOMELAB_GEOIP_DOWNLOAD", raising=False)


@pytest.fixture
def packed(tmp_path):
    with open(build(tmp_path / "source.mmdb"), "rb") as f:
        return gzip.compress(f.read())


@pytest.fixture
def folder(tmp_path):
    return str(tmp_path / "geoip")


def test_fetches_this_month_and_then_leaves_it(packed, folder):
    site = Site({NOW: packed})
    assert geoip_update.update(folder, TODAY, site) == NOW
    assert os.listdir(folder) == [NOW]
    assert geo.Locator(paths=[os.path.join(folder, NOW)]).lookup("81.2.69.160")["country"] == "GB"
    assert geoip_update.update(folder, TODAY, site) is None and site.asked == [NOW]


def test_takes_last_month_until_this_one_is_out_then_replaces_it(packed, folder):
    early = Site({BEFORE: packed})
    assert geoip_update.update(folder, TODAY, early) == BEFORE and early.asked == [NOW, BEFORE]
    # Still not out: only asks for the newer one.
    early.asked.clear()
    assert geoip_update.update(folder, TODAY, early) is None and early.asked == [NOW]
    assert geoip_update.update(folder, TODAY, Site({NOW: packed})) == NOW
    assert os.listdir(folder) == [NOW]


def test_january_looks_back_to_december():
    assert geoip_update.month_names("city", datetime.date(2027, 1, 1))[1] == "dbip-city-lite-2026-12.mmdb"


@pytest.mark.parametrize("body", [b"not a gzip file", gzip.compress(b"not a database")])
def test_a_bad_download_leaves_nothing_behind(folder, body):
    with pytest.raises(Exception):
        geoip_update.update(folder, TODAY, Site({NOW: body}))
    assert os.listdir(folder) == []


def test_a_cut_off_download_keeps_the_old_file(packed, folder):
    geoip_update.update(folder, TODAY, Site({BEFORE: packed}))
    with pytest.raises(EOFError):
        geoip_update.update(folder, TODAY, Site({NOW: packed[:len(packed) // 2]}))
    assert os.listdir(folder) == [BEFORE]


def test_an_oversized_download_is_refused(packed, folder, monkeypatch):
    monkeypatch.setattr(geoip_update, "MAX_SIZE", 10)
    with pytest.raises(OSError):
        geoip_update.update(folder, TODAY, Site({NOW: packed}))
    assert os.listdir(folder) == []


def test_neither_month_published_is_an_error(folder):
    with pytest.raises(urllib.error.HTTPError):
        geoip_update.update(folder, TODAY, Site())


def test_a_country_only_copy_stays_country_only(packed, folder):
    os.makedirs(folder)
    open(os.path.join(folder, "dbip-country-lite-2026-02.mmdb"), "wb").close()
    site = Site({"dbip-country-lite-2026-03.mmdb": packed})
    assert geoip_update.update(folder, TODAY, site) == "dbip-country-lite-2026-03.mmdb"


def local_locator(folder, monkeypatch):
    monkeypatch.setattr(geo, "LOCAL_DIR", folder)
    monkeypatch.setattr(geo, "SYSTEM_CANDIDATES", [])
    monkeypatch.delenv("HOMELAB_GEOIP", raising=False)
    return geo.Locator()


def test_the_map_has_the_database_at_once(packed, folder, monkeypatch):
    locator = local_locator(folder, monkeypatch)
    assert locator.info() is None
    assert geoip_update.check(locator, folder, TODAY, Site({NOW: packed})) == NOW
    assert locator.lookup("81.2.69.160")["city"] == "London"


def test_a_database_from_elsewhere_is_left_in_charge(tmp_path, folder):
    other = geo.Locator(paths=[build(tmp_path / "GeoLite2-City.mmdb", kind="GeoLite2-City")])
    site = Site()
    assert geoip_update.check(other, folder, TODAY, site) is None and site.asked == []


@pytest.mark.parametrize("value", ["off", "OFF", "no", "0", "false"])
def test_can_be_switched_off(folder, monkeypatch, value):
    monkeypatch.setenv("HOMELAB_GEOIP_DOWNLOAD", value)
    site = Site()
    assert geoip_update.check(local_locator(folder, monkeypatch), folder, TODAY, site) is None
    assert site.asked == []


def test_the_server_looks_daily_and_retries_sooner_after_a_failure(monkeypatch):
    results, waits = [OSError("no route"), NOW], []

    def check(locator):
        result = results.pop(0)
        if isinstance(result, Exception):
            raise result
        return result

    async def sleep(seconds):
        waits.append(seconds)
        if len(waits) == 3:
            raise asyncio.CancelledError

    monkeypatch.setattr(geoip_update, "check", check)
    monkeypatch.setattr(asyncio, "sleep", sleep)
    with pytest.raises(asyncio.CancelledError):
        asyncio.run(main.geoip_loop())
    assert waits == [geoip_update.FIRST_CHECK, geoip_update.RETRY_AFTER, geoip_update.CHECK_EVERY]
