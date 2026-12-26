# 24MM and 26BEV status

The 2026 RAV4 PHEV is generation `24MM`. The older REST routes do not serve
that generation. Status, electric, and telemetry failed together:

- status: HTTP 500, `ONE-RR-20028`
- electric: HTTP 500, `ONE-RES-10015`
- telemetry: HTTP 400, invalid generation, code `1003`

`1003` is an API error code. It is not the generation string. Changing
header case does not put a 24MM car on those routes. `docs/HEADER_FIX.md`
describes that header-case attempt. This note describes the change that
replaced it.

myToyota Connect 13.6.0 reads `24MM` and `26BEV` with one GraphQL query,
`GetVehicleStatus`, on `api.telematicsct.com.au`. The same document carries
doors, telemetry, and electric data. `21MM` and older stay on the REST routes.

## How a poll chooses a route

`custom_components/toyota_au/graphql.py` is new. `api.py` loads it with a
normal import inside Home Assistant, and by file path when `tools/probe.py`
loads `api.py` on its own.

`ToyotaClient.get_vehicle_data` branches on the vehicle-list `generation`:

- `24MM` and `26BEV` (any letter case) skip the three REST routes and POST
  `GetVehicleStatus` once.
- Any other generation still uses REST, with the header names those routes
  already used: both `x-generation` and `generation` on every call. The
  per-endpoint names (`X-GENERATION`, and `X-REGION` plus `X-BRAND` on the
  electric call) are used only for `24MM` and `26BEV`.
- If that REST call fails on status, electric, and telemetry together, and
  the errors match `invalid generation`, `ONE-RR-20028`, or `ONE-RES-10015`,
  the same GraphQL query is tried once. A GraphQL success drops the REST
  errors. A GraphQL failure keeps both.

The vehicle list itself stays on REST. The client remembers `generation`,
`brand`, `fuelType`, and `evVehicle` from that list and uses them for the
status call.

A body that mentions DPoP raises an error that names Play Integrity. This
client does not build a DPoP proof. On the 2026 RAV4 PHEV the query succeeded
with the account bearer and the two profile keys below.

## What the GraphQL body becomes

`map_vehicle_status` projects `getVehicleStatus` onto the status, electric,
and telemetry shapes the existing entities already read. The separate
location endpoint stays empty. Coordinates from the query are copied onto
the status and telemetry objects.

Mapped fields:

- Doors, windows, hatch, hood, and moonroof become the Australian
  `vehicleStatus` category list. `Not Supported`, `Unsupported`, `Unknown`,
  and `N/A` are dropped, so those entities are not created.
- Odometer comes from `telemetry.odo`. Fuel range comes from `telemetry.range`.
- Tyres come from `vehicleState.tires`, preferring psi, then kPa, then bar.
- EV range comes from `electric.battery.travelableDistance`. Range with air
  conditioning comes from `travelableDistanceAC`. The kilometres value is
  kept as Toyota sent it.
- Remaining charge time is converted to minutes from hours or seconds.

Plug and charge text is mapped onto the codes the binary sensors already
understand:

| GraphQL word | Result |
| --- | --- |
| charging, charge | plug code 40 (charging) |
| quick charging, DC charging | plug code 56 |
| plugged, plugged in, connected | plug code 36 (plugged in) |
| unplugged and the other disconnected words | plug code 0 |
| VehicleStop, stopped, not charging, idle | the text `not charging` |

A charging word wins over a plug word. An unknown word is kept as text for
the charging-status sensor.

## Battery percent

The battery sensor still reads
`electric.vehicleInfo.chargeInfo.chargeRemainingAmount`. For a GraphQL car
that field is filled with the percent the myToyota home widget shows, which
depends on the powertrain.

The app decides the powertrain from the vehicle list, and `is_phev` follows
that:

- `evVehicle` true and fuel type `E` is a battery EV.
- Fuel type `I` is a plug-in hybrid.
- Any other `evVehicle` is also treated as a plug-in hybrid.

The widget then reads a different field on `electric.battery`:

| Powertrain | Field copied into the battery sensor |
| --- | --- |
| Plug-in hybrid | `plugInEnergy`, when it is a percent |
| Battery EV | `stateOfChargeDisplay` |
| Neither of those is a percent | `chargeRemainingAmount` |

On the 2026 RAV4 PHEV (fuel type `I`, `evVehicle` true) a live read had
`chargeRemainingAmount` 100%, `stateOfChargeDisplay` 100%, and `plugInEnergy`
61%. The home widget uses `plugInEnergy`. There is no separate 12V field in
`GetVehicleStatus`. A missing unit on these three fields is treated as
percent. A km or kWh unit is not used as the battery percent.

Pre-24 cars still take their battery percent from the REST
`chargeRemainingAmount` or `batteryLevel` paths. Those responses do not go
through this mapper, and their REST requests keep the original header names.

## Profile keys

The GraphQL `x-api-key` is not in the source tree. It is a profile field,
`graphql_api_key`, left as `FILL_IN` in `profiles/au_template.json`. Obtain
it from your own app install and put it in `<config>/toyota_au_profile.json`.
This project does not distribute it.

On a GraphQL request the headers are:

- `x-api-key`: `graphql_api_key`
- `x-resolver-api-key`: the existing `api_key`

On the older REST routes, `api_key` is still sent as `x-api-key`.
`client_secret` is unchanged.

`graphql_base_url` is optional. When it is omitted the client uses
`https://api.telematicsct.com.au`. A value that is present must be a plain
https URL, same rule as the other hosts.

`Profile.from_dict` rejects a missing or `FILL_IN` `graphql_api_key`.
Diagnostics redact `graphql_api_key` along with `api_key` and `client_secret`.
A GraphQL failure names `graphql_api_key` and `graphql_base_url` as the
profile fields to check.

Completed profiles stay out of git. `.gitignore` already excludes
`profiles/au.json` and `toyota_au_profile.json`.

## Files

- `custom_components/toyota_au/graphql.py`: new. Query document, generation
  check, plug-in hybrid check, and the mapper.
- `custom_components/toyota_au/api.py`: route branch, GraphQL POST, profile
  fields, vehicle fuel type, diagnostics redaction.
- `profiles/au_template.json`: `graphql_base_url` and `graphql_api_key`.
- `docs/PROFILE.md` and `SECURITY.md`: the third user-supplied value.
- `tests/test_graphql.py`: new. Route choice, mapper, plug-in hybrid battery
  61 against the other two percents at 100, battery-EV display percent, and
  the Home Assistant entities.
- `tests/mock_toyota.py`: fake `POST /graphql`, and REST rejections that
  match a 24MM car.
- `tests/conftest.py`: the fake server also replaces `graphql_base_url`.
- `tests/test_integration.py`: the new profile field is required,
  diagnostics hide it, and a 21MM poll still sends `x-generation` and
  `generation` with no `X-REGION` or `X-BRAND`.
- `custom_components/toyota_au/sensor.py` and `translations/en.json`:
  plug-in hybrid fuel level, fuel range, total range, and total range with
  A/C. On a plug-in hybrid the existing range sensors are named EV range
  and EV range with A/C.

The battery entity still reads `chargeRemainingAmount`. The mapper writes
the home-widget percent onto that path.

## Tests

`117` tests passed, including the GraphQL cases and the 21MM header check.
The fake GraphQL key in the tests is a stand-in string in the test profile.
It is not a Toyota key.
