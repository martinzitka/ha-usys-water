# Architecture: one integration, several utilities

[Česky](cs/architecture.md)

Status: agreed, in development. This replaces the Beroun-only scope in the
[specification](../zadani-ha-vak-beroun.md), whose other requirements still apply.

## What is shared

Several Czech water utilities run the `InternetUSYS` customer portal. The login
form matches across them, but the source of smart meter data can differ:

| Utility | Portal | Meter data |
|---|---|---|
| VAK Beroun | `https://zakaznik.vakberoun.cz` | Portal page `ProfileData.aspx`, see [api.md](api.md) |
| VAK Pardubice | `https://zakaznik.vakpce.cz` | Portal page `ProfileData.aspx` (per vak-pardubice-vodomer) |
| BVK Brno | `https://zis.bvk.cz` | SUEZ eMIS (per bvk_water_monitor) |
| OVAK Ostrava | `https://zis.ovak.cz` | SUEZ eMIS (per ovak-water) |

## Design

- **Domain:** `usys_water`, shown to users as "Czech water portals (USYS)". The domain
  itself is not tied to Czechia, because the portal also has other languages built in.
- **Languages:** English and Czech, for both the user interface and the documentation.
- **Setup:** choose a known utility or "Other" and enter the portal's base URL, then
  e-mail and password.
- **Portal client:** takes the base URL; handles login, session and navigation.
- **Data source:** a small interface returning meters and timestamped readings. Each
  source (portal page, SUEZ, ...) is one implementation. Only Beroun's is built first.
- **Everything else** (entities, statistics, leak detection) uses readings only and
  knows nothing about the utility.
- **Identity:** config entries, devices and statistics are keyed by portal host as well
  as account or meter, because meter numbers may repeat between utilities.

## Polling

- The interval is a user setting in the integration's options, changeable at any time
  without a restart: default 6 hours (4 times a day), minimum 1 hour, maximum 24 hours.
- Each wait gets a random extra of up to 10 minutes, so that installations do not all call the portal at once. No published terms were found; the
  low rate is a courtesy.
- Each load returns every hourly reading in the selected period, so slow polling loses
  no detail. Missed polls are filled in by the next successful one.
- Routine polls use the portal's default period (one month in our test), which needs no
  extra request. A longer period is loaded only for the initial import or a longer gap.
- After an error, wait 30 minutes, then twice as long each time, up to the normal interval.
  At startup this needs Home Assistant **2026.12**, the minimum version: older ones ignore
  the requested wait and retry within seconds.
- Reuse the session while it lasts; back off on errors.
- A rejected login is repeated once, after 2 hours, because a portal in trouble can look
  the same as a wrong password. After a second rejection the integration asks the user and
  stops logging in by itself. Each manual reload of the integration tries once more, at once.
  Saving changed options does not shorten the 2-hour wait, and once the integration has
  stopped, it only asks for the password again. If a manual reload finds the portal
  unreachable, the usual retries after an error apply, and saving changed options then retries
  at once. Home Assistant repeating a failed setup right after its start does not shorten the
  wait either. A successful load, a login accepted in the password or Reconfigure form, or a
  restart of Home Assistant starts afresh.

## Contract versions

The portal can list one consumption place several times: the accounting system creates a
new contract version after billing changes (price component, price code, ...). Rows in the
list are therefore **not** separate places. Identify a device by its meter, merge rows that
lead to the same meter, and never add their readings together. Which row carries current
data must be checked, not assumed from its position.

## When some places fail

The first import fixes the starting point of a meter's statistic, so a meter is imported only
when its older history is complete. If a place fails during the yearly load:

- Meters delivered by the failed row in the regular load just before wait, even if their other
  rows were read. The rest are imported.
- All meters wait if it is not certain which meters the row has: it was not read in that load, a
  metering point in it delivered nothing, or the number of rows changed.
- The place list is opened again after each failure. If that fails, the session ended or the
  list changed, the whole load fails. There is no additional login.
- A meter also waits if a row that has just delivered its recent readings delivers no older ones.
- Each such load counts as one failure for the message in Repairs.

Known limit: if a failed row now delivers only other meters, but also holds older readings of
this one (a meter moved between places), this is not recognised.

## Rules for a custom URL

- HTTPS only, reduced to scheme, host and optional path. No embedded credentials.
- Before asking for a password, check that the page is an InternetUSYS login form.
- Never send the password to another host, including after a redirect.
- If login works but no known data source is found, say so clearly. Do not guess.
- List a utility as supported only after someone has confirmed it with a real account.
