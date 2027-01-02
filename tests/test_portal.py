"""Portal client against a small simulated portal over real HTTP. All data is invented."""
import base64
import logging
from datetime import UTC, datetime
from decimal import Decimal

import aiohttp
import pytest
from aiohttp import web
from aiohttp.test_utils import TestServer
from portal import (
    Period,
    PortalAuthError,
    PortalConnectionError,
    PortalFormatError,
    PortalNoDataError,
    PortalPartialError,
    UsysPortal,
    normalize_base_url,
    parse_readings,
)
from portal_probe import daily_use, read_env

DIALOG = "ctl00$ctl00$lvLoginForm$LoginDialog1$"
PLACES = "ctl00$ctl00$ContentPlaceHolder1Common$ContentPlaceHolder1$gvConsumptionPlaces"
MENU = "ctl00$ctl00$ctl00$MainMenu1$"
FILTER = ("ctl00$ctl00$ctl00$ContentPlaceHolder1Common$ContentPlaceHolder1$"
          "UserDataContentPlaceHolder$GraphFilter1$")
SECRET = "Pri5erne-tajne"


def store(rows):
    """rows: (month from 1, day, hour, {meter: value as text})"""
    items = []
    for month, day, hour, values in rows:
        cells = "".join(f',"DEVICE-{k}":{v}' for k, v in values.items())
        items.append(f'{{"COL_CDAT":new Date(2026,{month - 1},{day},{hour},0,0),"COL_CONS":null{cells}}}')
    return "{\\'storeData\\':\\'" + base64.b64encode(f"[{','.join(items)}]".encode()).decode() + "\\'}"


class FakePortal:
    def __init__(self):
        self.places = [{"A 1": [(12, 1, 10, "1.5"), (12, 1, 11, "1.6")]}]
        self.sessions, self.logins, self.reads, self.period = {}, 0, [], "M"
        self.login_redirect, self.status, self.server = None, 200, None
        # (place, metering point) whose yearly data fail -> what else happens then.
        self.broken, self.requests = {}, 0
        self.app = web.Application()
        self.app.router.add_route("*", "/{path:.*}", self.handle)

    def form(self, name, extra, prefix="ctl00$ctl00$"):
        body = (f'InternetUSYS.dll <form action="./{name}"><input type="hidden" name="__VIEWSTATE" '
                f'value="vs-{name}">{extra}</form><script>x("{prefix}ToolkitScriptManager1")</script>')
        return web.Response(text=body, content_type="text/html")

    def redirect(self, path):
        return web.Response(text=f"1|#||4|9|pageRedirect||%2f{path}|", content_type="text/plain")

    def link(self, target, arg=""):
        return f'<a href="javascript:__doPostBack(&#39;{target}&#39;,&#39;{arg}&#39;)">x</a>'

    def fails(self, place, point):
        if self.period != "Y" or (place, point) not in self.broken:
            return False
        if action := self.broken[place, point]:
            action()
        return True

    async def handle(self, request):
        self.requests += 1
        if self.status != 200:
            return web.Response(status=self.status, text="secret page")
        path = request.path.strip("/").lower() or "default.aspx"
        sid = request.cookies.get("ASP.NET_SessionId")
        if request.method == "GET":
            if path == "default.aspx" or sid not in self.sessions:
                response = self.form("Default.aspx", f'<input name="{DIALOG}edEmail"><input type="password" '
                                     f'name="{DIALOG}edPassword"><input type="submit" '
                                     f'name="{DIALOG}btnLogin" value="Vstoupit">')
                if not sid:
                    response.set_cookie("ASP.NET_SessionId", f"s{self.logins}")
                return response
            if path == "consumptionplacelist.aspx":
                return self.form("ConsumptionPlaceList.aspx", "".join(
                    self.link(PLACES, f"Show${i}") for i in range(len(self.places))))
            place = self.places[self.sessions[sid]]
            if path == "userdata/maininfo.aspx":
                return self.form("MainInfo.aspx", self.link(MENU + "btnProfileData") if place else "",
                                 "ctl00$ctl00$ctl00$")
            if path == "userdata/profiledata.aspx":
                self.reads.append(self.sessions[sid])
                if self.fails(self.sessions[sid], 0):
                    return web.Response(status=500, text="secret page")
                periods = "".join(f'<option value="{p}"{" selected" * (p == self.period)}>' for p in "WMYU")
                points = "".join(f'<option value="{i}">' for i in range(len(place)))
                return self.form("ProfileData.aspx",
                                 f'<select name="{FILTER}edGraphLength">{periods}</select>'
                                 f'<select name="{FILTER}edMeteringPoint">{points}</select>'
                                 + self.chart(place, 0), "ctl00$ctl00$ctl00$")
        data = await request.post()
        assert data["__ASYNCPOST"] == "true" and data["__VIEWSTATE"].lower().endswith(path.split("/")[-1])
        assert request.headers["X-MicrosoftAjax"] == "Delta=true"
        if path == "default.aspx":
            self.logins += 1
            if data[DIALOG + "edPassword"] != SECRET or data[DIALOG + "btnLogin"] != "Vstoupit":
                return web.Response(text="1|#||4|5|updatePanel|x|wrong|", content_type="text/plain")
            self.sessions[sid] = 0
            if self.login_redirect:
                return web.Response(text=f"1|#||4|9|pageRedirect||{self.login_redirect}|")
            return self.redirect("ConsumptionPlaceList.aspx")
        if path == "consumptionplacelist.aspx":
            self.sessions[sid] = int(data["__EVENTARGUMENT"].removeprefix("Show$"))
            return self.redirect("UserData%2fMainInfo.aspx")
        if path == "userdata/maininfo.aspx":
            return self.redirect("Userdata%2fProfileData.aspx")
        self.period = data[FILTER + "edGraphLength"]
        place, point = self.places[self.sessions[sid]], int(data.get(FILTER + "edMeteringPoint", 0))
        if self.fails(self.sessions[sid], point):
            return web.Response(status=500, text="secret page")
        return web.Response(text="1|#||4|5|updatePanel|x|" + self.chart(place, point))

    def chart(self, place, index):
        if not place:
            return ""
        name = list(place)[index]
        rows = place[name] if self.period != "Y" else [(1, 1, 0, "0.5"), *place[name]]
        return store([(m, d, h, {name: v}) for m, d, h, v in rows])


class LocalPortal(UsysPortal):
    _schemes = ("http",)


@pytest.fixture
async def fake():
    portal = FakePortal()
    portal.server = TestServer(portal.app)
    await portal.server.start_server()
    yield portal
    await portal.server.close()


@pytest.fixture
async def connect(fake):
    sessions = []

    def make(password=SECRET):
        session = aiohttp.ClientSession(cookie_jar=aiohttp.CookieJar(unsafe=True))
        sessions.append(session)
        return LocalPortal(session, str(fake.server.make_url("/")), "a@example.com", password)

    yield make
    for session in sessions:
        await session.close()


async def test_reads_meter_in_utc(connect):
    client = connect()
    await client.async_check_portal()
    meter = (await client.async_get_meters())["A 1"]
    assert (meter.last_time, meter.last_state) == (datetime(2026, 12, 1, 11, tzinfo=UTC), Decimal("1.6"))


async def test_session_is_reused_and_renewed(fake, connect):
    client = connect()
    await client.async_get_meters()
    await client.async_get_meters()
    assert fake.logins == 1
    fake.sessions.clear()
    assert await client.async_get_meters()
    assert fake.logins == 2


async def test_rejected_password_is_never_repeated(fake, connect):
    client = connect("wrong")
    for _ in range(3):
        with pytest.raises(PortalAuthError):
            await client.async_get_meters()
    assert fake.logins == 1
    client.allow_login()
    for _ in range(2):
        with pytest.raises(PortalAuthError):
            await client.async_get_meters()
    assert fake.logins == 2


async def test_contract_versions_are_one_meter(fake, connect):
    old, new = [(12, 1, 9, "1.4"), (12, 1, 10, "1.5")], [(12, 1, 10, "1.5"), (12, 1, 11, "1.6")]
    fake.places = [{"A 1": old}, {"A 1": new}]
    client = connect()
    meters = await client.async_get_meters()
    assert list(meters) == ["A 1"]
    assert list(meters["A 1"].readings.values()) == [Decimal("1.4"), Decimal("1.5"), Decimal("1.6")]
    fake.reads.clear()
    await client.async_get_meters()
    assert fake.reads == [1]  # Only the row with current data from now on.
    fake.places.append({"A 1": new})
    fake.reads.clear()
    await client.async_get_meters()
    assert fake.reads == [0, 1, 2]  # The list changed, so look at everything again.


async def test_several_places_and_meters(fake, connect):
    fake.places = [{"A 1": [(12, 1, 1, "1")], "B 2": [(12, 1, 1, "2")]}, {}, {"C 3": [(12, 1, 1, "3")]}]
    meters = await connect().async_get_meters()
    assert {name: int(m.last_state) for name, m in meters.items()} == {"A 1": 1, "B 2": 2, "C 3": 3}


async def test_period_is_changed_only_when_needed(fake, connect):
    client = connect()
    assert len((await client.async_get_meters(Period.YEAR))["A 1"].readings) == 3
    assert fake.period == "Y"
    assert len((await client.async_get_meters())["A 1"].readings) == 2
    assert fake.period == "M"


OLD, NEW = [(12, 1, 9, "1.4")], [(12, 1, 10, "1.5")]
# An old contract version: nothing in the regular period, only older readings.
SILENT = []


@pytest.mark.parametrize(("places", "broken", "complete"), [
    ([{"A 1": NEW}, {"B 2": NEW}], [(1, 0)], {"A 1"}),
    ([{"A 1": NEW}, {"B 2": NEW}], [(0, 0)], {"B 2"}),
    ([{"A 1": NEW}, {"B 2": NEW}], [(0, 0), (1, 0)], set()),
    # Any failed row of a meter holds it back, whichever of its other rows were read.
    ([{"A 1": OLD}, {"A 1": NEW}, {"B 2": NEW}], [(0, 0)], {"B 2"}),
    ([{"A 1": OLD}, {"A 1": NEW}, {"B 2": NEW}], [(1, 0)], {"B 2"}),
    # Failed after the first of two metering points.
    ([{"A 1": NEW, "B 2": NEW}, {"C 3": NEW}], [(0, 1)], {"C 3"}),
    # A row that can be read does not matter, even if nobody knew its meter.
    ([{"A 1": SILENT}, {"A 1": NEW}, {"B 2": NEW}], [(2, 0)], {"A 1"}),
])
async def test_failed_place_holds_back_only_its_meters(fake, connect, places, broken, complete):
    fake.places = places
    client = connect()
    everything = set(await client.async_get_meters())
    fake.broken = dict.fromkeys(broken)
    with pytest.raises(PortalPartialError, match="500") as error:
        await client.async_get_meters(Period.YEAR)
    assert set(error.value.meters) == complete
    assert all(min(m.readings).month == 1 for m in error.value.meters.values())
    fake.broken = {}
    assert set(await client.async_get_meters()) == everything  # Regular reads are not affected.
    assert set(await client.async_get_meters(Period.YEAR)) == everything
    assert fake.logins == 1


@pytest.mark.parametrize(("places", "regular_reads", "broken"), [
    ([{"A 1": NEW}, {"B 2": NEW}], 0, (1, 0)),
    ([{"A 1": SILENT}, {"A 1": NEW}, {"B 2": NEW}], 1, (0, 0)),
    ([{"B 2": NEW, "A 1": SILENT}, {"A 1": NEW}], 1, (0, 0)),
    ([{"A 1": NEW}, {}], 1, None),
    # The second regular read skips the old row, so its meter is no longer certain.
    ([{"A 1": OLD}, {"A 1": NEW}, {"B 2": NEW}], 2, (0, 0)),
])
async def test_failed_row_of_unknown_meter_holds_back_all(fake, connect, places, regular_reads, broken):
    fake.places = places
    client = connect()
    for _ in range(regular_reads):
        await client.async_get_meters()
    if broken is None:  # The place without a smart meter got one.
        fake.places, broken = [{"A 1": NEW}, {"B 2": NEW}], (1, 0)
    fake.broken = {broken: None}
    with pytest.raises(PortalConnectionError, match="500"):
        await client.async_get_meters(Period.YEAR)


async def test_changed_list_makes_rows_unknown(fake, connect):
    fake.places = [{"A 1": NEW}, {"B 2": NEW}]
    client = connect()
    await client.async_get_meters()
    fake.places = [{"A 1": NEW}, {"A 1": OLD}, {"B 2": NEW}]
    fake.broken = {(1, 0): None}
    with pytest.raises(PortalConnectionError):
        await client.async_get_meters(Period.YEAR)


@pytest.mark.parametrize("place", [0, 1])
@pytest.mark.parametrize("trouble", ["session", "portal", "list"])
async def test_trouble_of_the_whole_portal_is_not_partial(fake, connect, place, trouble):
    fake.places = [{"A 1": NEW}, {"B 2": NEW}]
    client = connect()
    await client.async_get_meters()
    at_failure = []

    def action():
        at_failure.append(fake.requests)
        if trouble == "session":
            fake.sessions.clear()
        elif trouble == "portal":
            fake.status = 503
        else:
            fake.places.append({})

    fake.broken = {(place, 0): action}
    with pytest.raises(PortalConnectionError):
        await client.async_get_meters(Period.YEAR)
    assert fake.logins == 1
    assert fake.requests == at_failure[0] + 1  # One look at the list, then stop.


async def test_row_without_its_older_readings_holds_back_the_meter(fake, connect):
    fake.places = [{"A 1": NEW}, {"A 1": OLD}, {"B 2": NEW}]
    client = connect()
    await client.async_get_meters()
    fake.places[1] = {}
    assert set(await client.async_get_meters(Period.YEAR)) == {"B 2"}


async def test_no_smart_meter(fake, connect):
    fake.places = [{}]
    with pytest.raises(PortalNoDataError):
        await connect().async_get_meters()


async def test_credentials_stay_on_the_portal(fake, connect):
    fake.login_redirect = "https%3a%2f%2fevil.example%2f"
    with pytest.raises(PortalFormatError, match="different site"):
        await connect().async_get_meters()


@pytest.mark.parametrize("status", [403, 429, 500, 503])
async def test_server_errors(fake, connect, status):
    fake.status = status
    with pytest.raises(PortalConnectionError, match=str(status)) as error:
        await connect().async_get_meters()
    assert "secret" not in str(error.value)


async def test_unreachable(fake, connect):
    client = connect()
    await fake.server.close()
    with pytest.raises(PortalConnectionError):
        await client.async_get_meters()


async def test_logs_contain_no_secrets(connect, caplog):
    caplog.set_level(logging.DEBUG)
    await connect().async_get_meters()
    for secret in (SECRET, "a@example.com", "A 1", "vs-"):
        assert secret not in caplog.text


@pytest.mark.parametrize(("value", "expected"), [
    ("https://zakaznik.example.cz", "https://zakaznik.example.cz/"),
    (" Zakaznik.Example.cz/Default.aspx?x=1 ", "https://zakaznik.example.cz/"),
    ("https://example.cz:8443/portal/", "https://example.cz:8443/portal/"),
])
def test_base_url(value, expected):
    assert normalize_base_url(value) == expected


@pytest.mark.parametrize("value", ["http://example.cz", "https://u:p@example.cz", "https://", "",
                                   "ftp://example.cz", "https://example.cz:abc"])
def test_bad_base_url(value):
    with pytest.raises(ValueError):
        normalize_base_url(value)


def test_unreadable_chart_data():
    for text in ("[{]", '[{"DEVICE-A":1}]', '[{"COL_CDAT":new Date(1)}]', "[1]", '{"a":1}'):
        raw = base64.b64encode(text.encode()).decode()
        with pytest.raises(PortalFormatError):
            parse_readings(f"'storeData':'{raw}'")
    assert parse_readings("no chart") == {} == parse_readings("'storeData':''")


def test_daily_use_skips_gaps():
    chart = store([(12, 1, 22, {"A": "10"}), (12, 1, 23, {"A": "10.1"}), (12, 2, 0, {"A": "10.3"}),
                   (12, 2, 5, {"A": "11"})])
    days = daily_use(parse_readings(chart)["A"].readings, local=False)
    assert list(days.values()) == [(Decimal("0.1"), 1), (Decimal("0.2"), 1)]


def test_env_file(tmp_path):
    path = tmp_path / ".env"
    path.write_text("# x\nPORTAL_EMAIL=a@example.com\nPORTAL_PASSWORD=\"a=b #c\"\n")
    assert read_env(path)["PORTAL_PASSWORD"] == "a=b #c"
    path.write_text("PORTAL_EMAIL=a@example.com\n")
    with pytest.raises(ValueError, match="PORTAL_PASSWORD"):
        read_env(path)
