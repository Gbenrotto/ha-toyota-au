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
  that this project does not distribute. You read them from your own copy of the
  app, which takes an Android device, a computer and about 45 minutes:
  [steps below](#get-the-two-values-from-your-app).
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

## Get the two values from your app

The integration needs an `api_key` and a `client_secret` that are stored inside
the myToyota Connect app. You read them once from your own copy of the app, on
your own computer. You don't need to root the phone, intercept any traffic or
change the app.

Allow about 45 minutes. You need:

- an Android phone or tablet with
  [myToyota Connect](https://play.google.com/store/apps/details?id=com.au.toyota.oneapp)
  installed from Google Play. If you use an iPhone, borrow an Android device:
  you only need the app installed, not signed in. Avoid APK download sites,
  because their copies may have been altered.
- a Windows, macOS or Linux computer and a USB cable
- [Android platform-tools](https://developer.android.com/tools/releases/platform-tools),
  which provides `adb`
- [jadx](https://github.com/skylot/jadx/releases), which opens Android apps for
  reading. On Windows, the `with-jre` download needs no separate Java. Otherwise
  install 64-bit Java 11 or later.

### 1. Copy the app to your computer

1. On the phone, open **Settings > About phone** and tap **Build number** seven
   times. Then turn on **USB debugging** in **Developer options**. Menu names
   vary a little between brands.
2. Connect the phone by USB and accept the debugging prompt on its screen.
3. In a terminal, check that the phone is listed, then find the app:

   ```
   adb devices
   adb shell pm path com.au.toyota.oneapp
   ```

4. The second command prints one or more lines starting with `package:`. Copy
   each file, leaving out the `package:` prefix:

   ```
   adb pull /data/app/EXAMPLE/base.apk
   ```

   Use the paths from your own phone. If there are several files, copy them all
   into the same folder.

### 2. Find the values

1. Start `jadx-gui` and open `base.apk`. Loading can take several minutes.
2. Open **Navigation > Text search** and tick both **Code** and **Resource**.
3. Search for these terms and open the results:

   | Value | Search for | What you are looking for |
   | --- | --- | --- |
   | `api_key` | `x-api-key`, then `telematicsct` | The long string of letters and digits sent in the `x-api-key` header to `onecdn.telematicsct.com.au` |
   | `client_secret` | `client_secret`, `clientSecret`, then `oauth2Callback` | The string used with the client ID `oneapp` when signing in to `login.toyotadriverslogin.com.au` |

4. If a result shows a name instead of the value, right-click the name and choose
   **Go to declaration**, or search for that name.
5. The app may hold settings for several countries or for testing. Use the ones
   next to the two Australian hosts above.
6. If nothing turns up, repeat the search in the other `.apk` files you copied.

### 3. Fill in and test your profile

1. Copy [`profiles/au_template.json`](profiles/au_template.json) to
   `toyota_au_profile.json` and replace the two `FILL_IN` entries.
2. Test it from a copy of this repository, as described in
   [docs/PROFILE.md](docs/PROFILE.md#check-your-profile-before-using-it-in-home-assistant).
   If sign-in fails, recheck the values before trying again: Toyota locks an
   account after too many failed attempts.
3. Turn off USB debugging, and delete the copied `.apk` files.

**Keep both values private.** Don't post them in issues, pull requests or
discussions. If a newer app version no longer matches these steps,
[open an issue](https://github.com/Gbenrotto/ha-toyota-au/issues) with the app
version and the step that failed, but not the values.

## Set up

1. Save your completed profile from the previous section as
   `<config>/toyota_au_profile.json`. [docs/PROFILE.md](docs/PROFILE.md) explains
   the other settings.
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
