"""Client for InternetUSYS customer portals. Independent of Home Assistant.

The login and navigation approach is adapted from vak-pardubice-vodomer
(c) 2026 Flamy69, MIT License. See THIRD_PARTY_NOTICES.md.

Portal pages contain personal data. Never log or raise their content.
"""
from __future__ import annotations

import asyncio
import base64
import binascii
import json
import logging
import re
from dataclasses import dataclass, field
from datetime import UTC, datetime
from decimal import Decimal
from enum import StrEnum
from html import unescape
from html.parser import HTMLParser
from urllib.parse import unquote, urljoin, urlsplit

import aiohttp

_LOGGER = logging.getLogger(__name__)

USER_AGENT = "Mozilla/5.0 (compatible; usys-water)"
TIMEOUT = aiohttp.ClientTimeout(total=60)
MAX_REDIRECTS = 5
PLACE_LIST = "ConsumptionPlaceList.aspx"
METER_PREFIX = "DEVICE-"

_POSTBACK = re.compile(r"__doPostBack\('([^']+)','([^']*)'\)")
_MANAGER = re.compile(r"ctl00[\w$]*\$ToolkitScriptManager1")
_PAGE_REDIRECT = re.compile(r"\|pageRedirect\|\|([^|]+)\|")
_DELTA = re.compile(r"\s*\d+\|")
_DELTA_ERROR = re.compile(r"\d+\|error\|\d+\|")
_STORE_DATA = re.compile(r"storeData\\?['\"]\s*:\s*\\?['\"]([A-Za-z0-9+/=]*)")
_JS_DATE = re.compile(r"new Date\(([^)]*)\)")


class PortalError(Exception):
    """Base error. Messages never contain page content."""


class PortalConnectionError(PortalError):
    """The portal is unreachable, overloaded or refuses the request."""


class PortalAuthError(PortalError):
    """The portal did not accept the login. Repeated only after allow_login()."""


class PortalFormatError(PortalError):
    """The portal answered with something this client does not understand."""


class PortalNoDataError(PortalError):
    """Login works, but no smart meter readings were found."""


class PortalPartialError(PortalError):
    """Some consumption places could not be read. Carries only meters read completely."""

    def __init__(self, message: str, meters: dict[str, Meter]) -> None:
        super().__init__(message)
        self.meters = meters


class Period(StrEnum):
    """Periods offered by the portal."""

    WEEK = "W"
    MONTH = "M"
    YEAR = "Y"


@dataclass(slots=True)
class Meter:
    """One meter with its readings: UTC time of reading -> state in m3."""

    name: str
    readings: dict[datetime, Decimal] = field(default_factory=dict)

    @property
    def last_time(self) -> datetime:
        return max(self.readings)

    @property
    def last_state(self) -> Decimal:
        return self.readings[self.last_time]


@dataclass(slots=True)
class _Page:
    url: str
    text: str


class _FormParser(HTMLParser):
    """Collect what a browser would submit."""

    def __init__(self) -> None:
        super().__init__()
        self.action = ""
        self.fields: dict[str, str] = {}
        self.buttons: dict[str, str] = {}
        self.options: dict[str, list[str]] = {}
        self._select: str | None = None

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        a = {key: value or "" for key, value in attrs}
        name = a.get("name", "")
        if tag == "form" and not self.action:
            self.action = a.get("action", "")
        elif tag == "input" and name and "disabled" not in a:
            kind = a.get("type", "text").lower()
            if kind == "submit":
                self.buttons[name] = a.get("value", "")
            elif kind in ("checkbox", "radio"):
                if "checked" in a:
                    self.fields[name] = a.get("value", "on")
            elif kind not in ("image", "button", "file", "reset"):
                self.fields[name] = a.get("value", "")
        elif tag == "select" and name and "disabled" not in a:
            self._select = name
            self.options[name] = []
        elif tag == "option" and self._select:
            self.options[self._select].append(a.get("value", ""))
            if "selected" in a or self._select not in self.fields:
                self.fields[self._select] = a.get("value", "")

    def handle_endtag(self, tag: str) -> None:
        if tag == "select":
            self._select = None


def normalize_base_url(value: str) -> str:
    """Return https://host[:port]/[path/]. Raise ValueError if not acceptable."""
    value = value.strip()
    if "://" not in value:
        value = f"https://{value}"
    parts = urlsplit(value)
    if parts.scheme.lower() != "https":
        raise ValueError("only https addresses are allowed")
    if not parts.hostname or parts.username is not None or parts.password is not None:
        raise ValueError("invalid address")
    host = parts.hostname.lower()
    if parts.port and parts.port != 443:  # .port also validates the number
        host += f":{parts.port}"
    # People paste the address of whatever page they are on.
    folders = [p for p in parts.path.split("/") if p]
    if folders and folders[-1].lower().endswith(".aspx"):
        folders.pop()
    return "/".join([f"https://{host}", *folders]) + "/"


def _parse_form(page: _Page) -> _FormParser:
    form = _FormParser()
    form.feed(page.text)
    if "__VIEWSTATE" not in form.fields:
        raise PortalFormatError("the page has no ASP.NET form")
    return form


def _one(names, ending: str) -> str:
    found = {name for name in names if name.endswith(f"${ending}")}
    if len(found) != 1:
        raise PortalFormatError(f"expected one '{ending}', found {len(found)}")
    return found.pop()


def _place_rows(page: _Page) -> list[str]:
    return sorted(
        {arg for _, arg in _POSTBACK.findall(unescape(page.text)) if re.fullmatch(r"Show\$\d+", arg)},
        key=lambda arg: int(arg[5:]),
    )


def _is_login_page(text: str) -> bool:
    return "$edPassword" in text


def parse_readings(text: str) -> dict[str, Meter]:
    """Extract meters from the chart data embedded in a page or a delta."""
    match = _STORE_DATA.search(text)
    if not match or not match.group(1):
        return {}

    def js_date(found: re.Match[str]) -> str:
        parts = [int(part) for part in found.group(1).split(",")]
        if len(parts) < 3:
            raise ValueError("unknown date format")
        parts[1] += 1  # JavaScript months start at 0.
        return f'"{datetime(*parts[:6]).isoformat()}"'

    meters: dict[str, Meter] = {}
    try:
        decoded = base64.b64decode(match.group(1), validate=True).decode("utf-8-sig")
        rows = json.loads(_JS_DATE.sub(js_date, decoded), parse_float=Decimal)
        for row in rows:
            # The portal's times are UTC all year, see docs/api.md.
            when = datetime.fromisoformat(row["COL_CDAT"]).replace(tzinfo=UTC)
            for key, value in row.items():
                if key.startswith(METER_PREFIX) and value is not None:
                    name = " ".join(key.removeprefix(METER_PREFIX).split())
                    meters.setdefault(name, Meter(name)).readings[when] = Decimal(value)
    except (binascii.Error, ArithmeticError, AttributeError, KeyError, TypeError, ValueError):
        # "from None": the original error could quote page content.
        raise PortalFormatError("the chart data has an unknown format") from None
    return meters


def _merge(target: dict[str, Meter], new: dict[str, Meter]) -> None:
    """Join readings of the same meter. Where times overlap, the fresher source wins."""
    for name, meter in new.items():
        known = target.get(name)
        if known is None:
            target[name] = meter
        elif meter.last_time >= known.last_time:
            known.readings = known.readings | meter.readings
        else:
            known.readings = meter.readings | known.readings


class UsysPortal:
    """One account on one portal.

    The session needs a cookie jar of its own: sharing one would mix up accounts.
    """

    _schemes = ("https",)

    def __init__(
        self, session: aiohttp.ClientSession, base_url: str, email: str = "", password: str = ""
    ) -> None:
        self._session = session
        self._base = base_url
        self._origin = urlsplit(base_url).netloc.lower()
        self._email = email
        self._password = password
        self._lock = asyncio.Lock()
        self._rejected = False
        self._signed_in = False
        self.login_count = 0
        # Rows of the place list worth reading, once known (see _read_places).
        self._rows: tuple[int, list[str]] | None = None
        # Meters of each row in the last regular read. Only rows where they are certain.
        self._owners: dict[str, set[str]] = {}

    async def async_check_portal(self) -> None:
        """Check, without credentials, that the address is an InternetUSYS portal."""
        page = await self._get(self._base)
        if "InternetUSYS" not in page.text or not _is_login_page(page.text):
            raise PortalFormatError("this is not an InternetUSYS login page")

    async def async_login(self) -> None:
        """Check the credentials. One attempt, never repeated here."""
        async with self._lock:
            await self._login()

    def allow_login(self) -> None:
        """Permit one more attempt after a rejected login. The caller limits how often."""
        self._rejected = False

    async def async_get_meters(self, period: Period = Period.MONTH) -> dict[str, Meter]:
        """Read all meters of the account, logging in only when needed.

        With Period.YEAR, a failure of single places raises PortalPartialError.
        """
        async with self._lock:
            page = await self._get(urljoin(self._base, PLACE_LIST)) if self._signed_in else None
            if page is None or _is_login_page(page.text):
                _LOGGER.debug("No valid portal session, logging in")
                page = await self._login()
            return await self._read_places(page, period)

    async def _login(self) -> _Page:
        self._signed_in = False
        if self._rejected:
            # Protects the account from being locked by repeated attempts.
            raise PortalAuthError("these credentials were already rejected")
        page = await self._get(self._base)
        if not _is_login_page(page.text):
            self._session.cookie_jar.clear()  # Still signed in: start clean.
            page = await self._get(self._base)
        form = _parse_form(page)
        password = _one(form.fields, "edPassword")
        dialog = password.rsplit("$", 1)[0]
        self.login_count += 1
        result = await self._submit(
            page,
            f"{dialog}$updatePanellAddress",
            button=_one(form.buttons, "btnLogin"),
            values={_one(form.fields, "edEmail"): self._email, password: self._password},
        )
        if _is_login_page(result.text) or result.url == page.url:
            self._rejected = True
            raise PortalAuthError("the portal did not accept the login")
        self._signed_in = True
        return result

    async def _read_places(self, page: _Page, period: Period) -> dict[str, Meter]:
        meters: dict[str, Meter] = {}
        rows = _place_rows(page)
        if not rows:
            # Some portals open the only place directly.
            _merge(meters, (await self._read_place(page, period))[0])
        # The list repeats a place for every version of its contract. Read all rows
        # once, then only those that delivered the freshest data of some meter.
        wanted = rows
        if self._rows and self._rows[0] == len(rows) and period is not Period.YEAR:
            wanted = self._rows[1]
        # Rows have no identity of their own and may shift, so what is known about them is
        # used only once, by the yearly read that follows a regular one.
        known = self._owners if self._rows and self._rows[0] == len(rows) else {}
        self._owners = {}
        owners: dict[str, set[str]] = {}
        held: set[str] = set()  # Meters whose readings may be incomplete.
        failure: PortalError | None = None
        best: dict[str, tuple[datetime, str]] = {}
        for index, row in enumerate(wanted):
            if index:
                page = await self._get(urljoin(self._base, PLACE_LIST))
            target = _one({t for t, a in _POSTBACK.findall(unescape(page.text)) if a == row},
                          "gvConsumptionPlaces")
            panel = target.split("$ContentPlaceHolder1Common")[0] + "$FormPanel"
            try:
                place = await self._submit(page, panel, target=target, argument=row)
                found, certain = await self._read_place(place, period)
            except PortalError as err:
                # The row could belong to any meter: nothing would be certainly complete.
                if period is not Period.YEAR or row not in known:
                    raise
                # Go on only if the portal still works, we are signed in and the list is the same.
                if _place_rows(await self._get(urljoin(self._base, PLACE_LIST))) != rows:
                    raise
                failure = failure or err
                held |= known[row]
                continue
            if certain:
                owners[row] = set(found)
            if period is Period.YEAR:
                # The regular read found these meters here, so their older readings are missing.
                held |= known.get(row, set()) - found.keys()
            for name, meter in found.items():
                if name not in best or meter.last_time > best[name][0]:
                    best[name] = (meter.last_time, row)
            _merge(meters, found)
        complete = {name: meter for name, meter in meters.items() if name not in held}
        if failure:
            raise PortalPartialError(str(failure), complete) from failure
        if not meters:
            self._rows = None
            raise PortalNoDataError("no smart meter readings found")
        if rows:
            self._rows = (len(rows), sorted({row for _, row in best.values()}))
            if period is not Period.YEAR:
                self._owners = owners
        _LOGGER.debug("Read %d meter(s) from %d of %d row(s)", len(meters), len(wanted), len(rows))
        return complete

    async def _read_place(self, page: _Page, period: Period) -> tuple[dict[str, Meter], bool]:
        """Return the meters, and whether every metering point delivered some readings."""
        targets = {t for t, _ in _POSTBACK.findall(unescape(page.text)) if t.endswith("$btnProfileData")}
        if not targets:
            return {}, False  # This place has no smart meter.
        target = _one(targets, "btnProfileData")
        panel = target.rsplit("$", 1)[0] + "$UpdatePanelMenu"
        page = await self._submit(page, panel, target=target)

        form = _parse_form(page)
        length = _one(form.fields, "edGraphLength")
        points = [name for name in form.options if name.endswith("$edMeteringPoint")]
        panel = length.rsplit("$", 1)[0] + "$ctl00"
        text = page.text
        if form.fields[length] != period:
            text = (await self._submit(page, panel, target=length,
                                       values={length: str(period)}, stay=True)).text
        meters = parse_readings(text)
        certain = bool(meters)
        # Several meters in one place: written from the form's structure, untested
        # against a real account because none was available.
        point = points[0] if points else None
        for value in form.options.get(point, []) if point else []:
            if value == form.fields[point]:
                continue
            answer = await self._submit(page, panel, target=point, stay=True,
                                        values={length: str(period), point: value})
            found = parse_readings(answer.text)
            certain = certain and bool(found)
            _merge(meters, found)
        return meters, certain

    async def _submit(
        self, page: _Page, panel: str, *, target: str = "", argument: str = "",
        button: str = "", values: dict[str, str] | None = None, stay: bool = False,
    ) -> _Page:
        """Send the page's form as the browser does.

        Follows the portal's redirect. With stay=True the answer itself is the result.
        """
        form = _parse_form(page)
        manager = _MANAGER.search(page.text)
        if not manager:
            raise PortalFormatError("the page has no script manager")
        data = {
            **form.fields, **(values or {}),
            manager.group(): f"{panel}|{target or button}",
            "__EVENTTARGET": target, "__EVENTARGUMENT": argument, "__ASYNCPOST": "true",
        }
        if button:
            data[button] = form.buttons[button]
        url = urljoin(page.url, form.action)
        answer = await self._request("POST", url, data)
        if not _DELTA.match(answer.text) or _DELTA_ERROR.match(answer.text):
            raise PortalFormatError("the portal reported an error")
        redirect = _PAGE_REDIRECT.search(answer.text)
        if redirect:
            result = await self._get(urljoin(url, unquote(redirect.group(1))))
            if not button and _is_login_page(result.text):
                raise PortalConnectionError("the portal session ended unexpectedly")
            return result
        if stay or button:
            return _Page(page.url, answer.text)
        raise PortalFormatError("the portal did not open the next page")

    async def _get(self, url: str) -> _Page:
        return await self._request("GET", url)

    async def _request(self, method: str, url: str, data: dict[str, str] | None = None) -> _Page:
        headers = {"User-Agent": USER_AGENT, "Accept-Language": "cs,en;q=0.8"}
        if data is not None:
            headers |= {
                "X-MicrosoftAjax": "Delta=true", "X-Requested-With": "XMLHttpRequest",
                "Origin": "/".join(self._base.split("/")[:3]), "Referer": url,
            }
        try:
            for _ in range(MAX_REDIRECTS + 1):
                self._check_host(url)
                async with self._session.request(
                    method, url, data=data, headers=headers, timeout=TIMEOUT, allow_redirects=False
                ) as response:
                    if response.status in (301, 302, 303, 307, 308):
                        if data is not None and response.status in (307, 308):
                            raise PortalFormatError("unexpected redirect of a form")
                        url = urljoin(url, response.headers.get("Location", ""))
                        method, data = "GET", None
                        continue
                    if response.status != 200:
                        raise PortalConnectionError(f"the portal answered HTTP {response.status}")
                    if "/errorpages/" in url.lower():
                        raise PortalConnectionError("the portal shows an error page")
                    return _Page(url, await response.text(encoding="utf-8", errors="replace"))
        except TimeoutError:
            raise PortalConnectionError("the portal did not answer in time") from None
        except aiohttp.ClientError as err:
            # Only the type: the text may contain an address with parameters.
            raise PortalConnectionError(f"cannot reach the portal ({type(err).__name__})") from None
        raise PortalFormatError("too many redirects")

    def _check_host(self, url: str) -> None:
        """Credentials and cookies must never leave the configured portal."""
        parts = urlsplit(url)
        if parts.scheme not in self._schemes or parts.netloc.lower() != self._origin:
            raise PortalFormatError("the portal redirected to a different site")
