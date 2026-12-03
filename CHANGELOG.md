# Changelog

## 1.0.0 (2026-12-03)
First public release.
- Read-only integration for Toyota Australia / New Zealand (myToyota Connect),
  tested on a 2023 bZ4X.
- Sign-in with locale, device description, SMS/email one-time code and
  "save device details"; token refresh with password re-use limited and
  rate-limited; remaining-attempts shown on a wrong password.
- Entities: battery, ranges, charging, plugged in, charge time, odometer, next
  service, tyre pressures, doors, locks, windows, hood, hatch, position, picture.
- Reconfigure flow, repair notice when Toyota's service changes, masked
  diagnostics.
- Example full-screen car dashboard view (`examples/car_view.yaml`).
- Brand icon, Marketplace (HACS) metadata and validation workflows.

## 0.2.0
- Working against a live Australian account (private).

## 0.1.0
- First build, driven by a region profile (private).
