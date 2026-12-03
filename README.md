# Toyota Connected Services Australia for Home Assistant

[![Validate](https://github.com/Gbenrotto/ha-toyota-au/actions/workflows/validate.yml/badge.svg)](https://github.com/Gbenrotto/ha-toyota-au/actions/workflows/validate.yml)
[![Tests](https://github.com/Gbenrotto/ha-toyota-au/actions/workflows/tests.yml/badge.svg)](https://github.com/Gbenrotto/ha-toyota-au/actions/workflows/tests.yml)

A **read-only** Home Assistant custom integration for cars on Toyota Australia's
**myToyota Connect** service. It shows battery, range, charging, doors, locks,
tyres, odometer and more, and never sends commands to the car.

> **Unofficial.** This project is not affiliated with, endorsed by or supported
> by Toyota. "Toyota", "bZ4X" and "myToyota Connect" are trademarks of their
> respective owners and are used here only to describe compatibility.

## Before you install

- **Tested on:** a 2023 Toyota bZ4X (battery EV) on an Australian account.
  Other models on myToyota Connect should sign in and list fine, but their data
  may be mapped differently. New Zealand uses the same app and should work with
  locale `en-NZ`, but is untested.
- **You need two values from Toyota's app** (an API key and a client secret)
  that this project does not distribute. See [docs/PROFILE.md](docs/PROFILE.md).
- **Terms of use:** using an unofficial client is likely outside the myToyota
  Connect terms. Toyota could block it or act on your account. You use it at
  your own risk.

## What you get

| Entity | Default |
| --- | --- |
| Battery %, range, range with A/C | on |
| Charging, plugged in | on |
| Charge time remaining (while charging) | on |
| Odometer, next service | on |
| Tyre pressures (four, in psi) | on |
| Locks (any unlocked), doors and windows (anything open) | on |
| Each door, hood and hatch | on |
| Each lock and each window | off |
| Picture of the car (from Toyota) | on |
| Charging status text, last update | diagnostic |
| Location | **off** (enabling it records the car's position in your history) |

Entities are created only for data your car reports, and appear later if a
request fails at startup.

**Read-only by design.** No lock, unlock, climate or charge commands, and it
never sends the "wake the car" request: it only reads what Toyota's cloud last
received from the car. **Refresh** asks Toyota's cloud again; it does not wake
the car.

## Install

### Through the Marketplace (HACS)

1. In HACS, open the menu and choose **Custom repositories**.
2. Add `https://github.com/Gbenrotto/ha-toyota-au`, type **Integration**.
3. Install **Toyota Connected Services Australia**, then restart Home Assistant.

### Manually

Copy `custom_components/toyota_au` into `<config>/custom_components/` and
restart Home Assistant.

## Set up

1. Complete your region profile from
   [`profiles/au_template.json`](profiles/au_template.json) (see
   [docs/PROFILE.md](docs/PROFILE.md)) and save it as
   `<config>/toyota_au_profile.json`.
2. **Settings > Devices & services > Add integration > Toyota Connected
   Services Australia.**
3. Enter your myToyota Connect email and password. If Toyota texts or emails a
   one-time code, a second step asks for it. "Save device details" is ticked
   for you, so later sign-ins should not need a code.

Poll interval defaults to 15 minutes (**Configure** on the integration, 5 to
720).

## When something changes

- **Profile changed:** edit `toyota_au_profile.json`, then restart or choose
  **Reconfigure** on the integration.
- **Toyota changed its service:** after several failed polls that aren't a
  password problem, a repair notice appears. It clears on the next good poll.
- **Wrong password:** Home Assistant asks you to sign in again, and shows how
  many attempts Toyota says remain before the account locks.
- **Debugging:** **Download diagnostics** on the integration gives the raw
  responses with identifying values masked. For logs:

  ```yaml
  logger:
    logs:
      custom_components.toyota_au: debug
  ```

## Example dashboard

[`examples/car_view.yaml`](examples/car_view.yaml) is a full-screen car view
(range, picture, battery ring, status list, stats row) built with
[button-card](https://github.com/custom-cards/button-card). It finds this
integration's entities by itself, so it needs no editing beyond the car name.
Add it as a new view in YAML mode.

## Security and privacy

- Your Toyota password and a refresh token are stored in Home Assistant's
  config store, as for other cloud integrations. Protect your backups.
- No request follows a redirect, and the password is submitted at most once per
  sign-in. Error messages, diagnostics and debug logs mask tokens, emails, VINs
  and coordinates.
- Report security problems privately: see [SECURITY.md](SECURITY.md).

## Removing it

Delete the integration in Home Assistant, remove
`<config>/custom_components/toyota_au` and `<config>/toyota_au_profile.json`,
and restart. Older backups still contain your credentials and the profile.

## Development

```
pip install pytest-homeassistant-custom-component
pytest
```

The tests run against a mock of Toyota's service, including response shapes
recorded from a real Australian car (with personal values replaced).

## Credits

The request pattern builds on [pytoyoda](https://github.com/pytoyoda/pytoyoda)
(MIT; see [NOTICE](NOTICE)). Licensed under the MIT licence.
