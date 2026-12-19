# The region profile

The integration keeps every Toyota-specific setting in one JSON file, the
**region profile**, instead of in its code. Home Assistant reads it from
`<config>/toyota_au_profile.json`.

## What is already filled in

[`profiles/au_template.json`](../profiles/au_template.json) contains the settings
for Toyota Australia and New Zealand (myToyota Connect), confirmed against a live
Australian account:

| Setting | Value |
| --- | --- |
| Login host and realm | `login.toyotadriverslogin.com.au`, realm `tmca` |
| Sign-in service | `signin_2.0` |
| OAuth client | `oneapp`, redirect `com.toyota.oneapp:/oauth2Callback`, scope `openid profile write`, PKCE `S256` |
| Vehicle API host | `onecdn.telematicsct.com.au` |
| Routes | vehicle list, status, EV status and telemetry under `/oneapi` and `/v1/remote/route` |
| Locale | `en-AU` (use `en-NZ` for a New Zealand account) |

## What you must add yourself

Two values are left as `FILL_IN`:

- `api_key`, sent as the `x-api-key` header on every vehicle request
- `client_secret`, the app's OAuth client secret

Both belong to Toyota's myToyota Connect app. **This project does not
distribute them and will not accept them in issues, pull requests or
discussions.** The README has steps for
[reading them from your own copy of the app](../README.md#get-the-two-values-from-your-app).
Doing so may be outside the app's terms of use, so it is your decision.

## Check your profile before using it in Home Assistant

`tools/probe.py` logs in once with your account and reports each step:

```
python3 -m venv .venv
.venv/bin/pip install aiohttp            # Windows: .venv\Scripts\pip install aiohttp
.venv/bin/python tools/probe.py --profile path/to/your_profile.json
```

- `--check-hosts` tests the two hosts without logging in.
- Each failure names the profile settings to recheck.
- It writes `probe_output.json` with identifying values masked. Check it before
  sharing it with anyone.

## Keep it private

Your completed profile contains Toyota's key and secret. Never commit it, paste
it into an issue, or put it anywhere public. `.gitignore` excludes the usual
file names.
