# Czech water portals (USYS) for Home Assistant

[Česky](README.cs.md)

Reads smart water meter data from the customer portals of Czech water utilities that run
on the USYS system (InternetUSYS), starting with **VAK Beroun**.

Unofficial project, not affiliated with any water utility or with USYS.
**Status: early version, tested with one VAK Beroun account.**

- [Architecture](docs/architecture.md)
- [Portal behaviour](docs/api.md)
- [Original specification](zadani-ha-vak-beroun.md) (Czech only)

The data arrives with a delay of several hours. It cannot protect you from a burst pipe;
use a local leak sensor or shut-off valve for that.

## Installation

Requires Home Assistant **2026.12** or newer.

### With HACS

1. In HACS, open the menu with three dots, choose **Custom repositories**, enter
   `https://github.com/martinzitka/ha-usys-water` and choose the type **Integration**.
2. Find **Czech water portals (USYS)** in HACS, download it and restart Home Assistant.

HACS then offers new versions as updates. If you copied the integration by hand before, just
install it the same way; your settings and history stay.

### By hand

1. Copy the folder `custom_components/usys_water` to `custom_components` in your Home
   Assistant configuration folder (the one with `configuration.yaml`).
2. Restart Home Assistant.

### Setup

1. Go to **Settings → Devices & services → Add integration** and search for **USYS**.
2. Choose your utility and log in as on the portal.

The integration's options have three pages:

- **General:** the load interval (1 to 24 hours, default 6) and, if your account has several
  meters, which of them to use.
- **Leak warnings:** see [below](#leak-warnings).
- **Water prices:** see [Costs](#costs).

To change the e-mail or password, choose **Reconfigure** in the integration's menu.

## Energy panel

Go to **Settings → Dashboards → Energy → Water consumption → Add water source** and choose
**Water meter** followed by your meter's number. That is the only water source to add.

- At first start, all hourly history offered by the portal is imported. Later loads add new
  hours and corrections, and fill in outages.
- If the older history repeatedly cannot be loaded, a message appears in **Settings →
  Repairs**. Until it loads, the Energy panel gets no new data of that meter.
- Water use appears at the hour it happened, but several hours late.
- Hours missing on the portal are not estimated. Their use is shown in the next known hour.
- A replacement meter gets its own statistic. Add it as another source and keep the old one.
- Removing the integration keeps the imported history.

### Costs

Home Assistant does not allow a fixed price for imported statistics, so those choices are
greyed out. The integration calculates the costs itself:

1. Open the integration's options, choose **Water prices** and add the price per m³,
   including sewage and VAT. Leave its day empty.
2. In the Energy panel, edit the water source, choose the option that uses a statistic
   **tracking total costs** and select **Water meter … cost**.

- The portal does not provide the price. You find it on your bill or in the utility's price
  list.
- The first price has no day and covers all earlier use. As long as there are any
  prices, exactly one of them must have no day.
- When the price changes, add another one with the day from which it applies, in the past or
  in the future. It is valid from the start of that day until the next change.
- To correct a price or move it to another day, edit it in the list. To delete it, remove it
  from the list. Without any price, costs are not calculated.
- Nothing is saved until you submit the page. The costs are then recalculated, for past use
  too.
- Prices entered with an hour in version 0.2.1 or older apply from the start of that day once
  you save the page. If two of them share a day, remove one first.
- Fixed yearly charges are not included. All meters of one account share the price.

## Sensors

Each water meter is a device with these sensors:

| Sensor | Unit | Note |
|---|---|---|
| Meter reading | m³ | Latest known state |
| Last complete day | L | Local day, midnight to midnight; its date is an attribute |
| This month | m³ | Month of the latest reading, so it changes a few hours after midnight |
| Last reading | time | Shows how old the data is |

The sensors keep their last values while the portal is unreachable. They are not offered in
the Energy panel on purpose, because they change hours after the water was used. Use
the hourly statistic described above.

## Leak warnings

Each meter also has these warnings. They show **Problem** or **OK**.

| Warning | Problem when | Options on the page **Leak warnings** |
|---|---|---|
| Suspected leak | Water was used in every one of the last 24 hours of readings | Number of hours; tolerance in litres (default 0) |
| Excessive daily use | More than your limit was used in the last complete day, or already in the day after it | Daily limit; without one, this warning does not exist |

- **They cannot warn of a burst pipe in time**, because the data is hours old. They help
  to find a running toilet or a dripping tap.
- Meters mostly count whole litres, so a leak below about 1 litre an hour can go unnoticed.
- If readings are missing or older than 24 hours, the warning is **unknown**, never OK.
  With a load interval above about 18 hours this can happen regularly.
- If something uses water every hour, raise the tolerance. The attribute with the lowest
  hourly use helps to choose it.

### Phone notification

Example automation. Replace the entity and the phone with yours:

```yaml
alias: Water leak warning
mode: queued
triggers:
  - trigger: state
    entity_id: binary_sensor.water_meter_suspected_leak
    not_from: unavailable  # No repeated message after a restart
    to: "on"
actions:
  - action: notify.mobile_app_my_phone
    data:
      title: Possible water leak
      message: >-
        Water has been used every hour for at least a day. Check toilets and taps.
```

## Reporting a problem

Download the diagnostics from the integration's menu and attach them to an
[issue](https://github.com/martinzitka/ha-usys-water/issues). They contain the utility, settings, counts
and times of readings and the last error, but no login, meter number, address or water use.
Home Assistant adds its version and a list of your custom integrations.

If the integration did not start, Home Assistant does not offer the diagnostics. Copy the
messages that mention `usys_water` from **Settings → System → Logs** instead. The log also
contains messages of other integrations, so do not attach all of it to a public issue.

## Checking your portal

You need [uv](https://docs.astral.sh/uv/). Copy `.env.example` to `.env`, fill in your login and run the read-only check. It logs in
once and prints the latest reading and 7 days of use.

    uv run tools/portal_probe.py

## Capturing portal traffic

A HAR file contains your password and personal data. Keep it in `captures/`, which git
ignores, and share only the sanitized copy, after checking it.

1. List your personal values in `captures/redact.txt`, one per line.
2. Record the HAR with the **All** filter selected and save it as `captures/portal.har`.
3. Run `python tools/sanitize_har.py captures/portal.har`.
4. Search `captures/sanitized/portal.har` for your name, address, date of birth and meter
   number.
5. Delete the original HAR when you no longer need it.

## Tests

Portal client and tools:

    uv run pytest

Inside Home Assistant, on Linux or WSL, in a separate environment so that the first command
stays fast:

    UV_PROJECT_ENVIRONMENT="$HOME/.cache/usys-water-ha" uv run --locked --group ha pytest -n 4 tests/ha

If you use the same folder from Windows and WSL, give uv in WSL its own environment for the other
commands too. Otherwise it replaces the `.venv` made on Windows:

    export UV_PROJECT_ENVIRONMENT="$HOME/.cache/usys-water-dev"

## Licence

[MIT](LICENSE). Parts are adapted from other projects, see [third-party notices](THIRD_PARTY_NOTICES.md).
