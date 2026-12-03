#!/usr/bin/env python3
"""Test (or sanity-check) a region profile against Toyota's API.

Run this on a laptop before touching Home Assistant.

    # macOS / Linux
    python3 -m venv .venv && .venv/bin/pip install aiohttp
    .venv/bin/python tools/probe.py                       # uses profiles/au.json
    # Windows
    py -m venv .venv && .venv\\Scripts\\pip install aiohttp
    .venv\\Scripts\\python tools\\probe.py

Modes:
    (default)         log in, call each endpoint once, write redacted responses
    --check-hosts     no login: confirm the two hosts answer (safe, no password)

Needs Python 3.11+. The password and any one-time code are prompted for and
never written to disk. Nothing here sends a command to the car.
"""

from __future__ import annotations

import argparse
import asyncio
import getpass
import importlib.util
import json
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_PROFILE = ROOT / "profiles" / "au.json"

try:
    import aiohttp
except ModuleNotFoundError:
    sys.exit(
        "aiohttp is not installed. Create a virtual environment and install it:\n"
        "  python3 -m venv .venv && .venv/bin/pip install aiohttp   (macOS/Linux)\n"
        "  py -m venv .venv && .venv\\Scripts\\pip install aiohttp   (Windows)"
    )

_spec = importlib.util.spec_from_file_location(
    "toyota_au_api", ROOT / "custom_components" / "toyota_au" / "api.py"
)
api = importlib.util.module_from_spec(_spec)
sys.modules["toyota_au_api"] = api
_spec.loader.exec_module(api)


def _load_profile(path: Path) -> "api.Profile":
    try:
        return api.Profile.from_dict(json.loads(path.read_text()))
    except FileNotFoundError:
        sys.exit(f"No profile at {path}. Copy profiles/au_template.json to it and fill it in (see docs/PROFILE.md).")
    except (ValueError, api.ProfileError) as err:
        sys.exit(f"Profile problem: {err}")


def _write_redacted(out: Path, data: dict) -> None:
    # 0600 so the output is not world-readable even before you review it.
    fd = os.open(out, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as handle:
        json.dump(data, handle, indent=2, default=str)


async def _check_hosts(profile: "api.Profile") -> int:
    async with aiohttp.ClientSession(cookie_jar=api.new_cookie_jar()) as session:
        client = api.ToyotaClient(session, profile, "", "")
        for label, line in (await client.check_hosts()).items():
            print(f"{label:5} {line}")
    return 0


async def _run(profile: "api.Profile", username: str, out: Path) -> int:
    password = getpass.getpass("myToyota Connect password: ")
    async with aiohttp.ClientSession(cookie_jar=api.new_cookie_jar()) as session:
        client = api.ToyotaClient(session, profile, username, password)
        otp = None
        while True:
            try:
                await client.login(otp)
                break
            except api.OtpRequired as err:
                otp = input(f"One-time code ({err.prompt}): ").strip()
            except api.InvalidAuth as err:
                print(f"FAIL login: {err.detail}")
                return 1
            except api.AuthError as err:
                print(f"FAIL {err.detail}")
                return 1
            except api.ToyotaError as err:
                print(f"FAIL {err.detail}")
                return 1
        print("OK   login")

        try:
            vehicles = await client.get_vehicles()
        except api.ToyotaError as err:
            print(f"FAIL {err.detail}")
            return 1
        print(f"OK   vehicles ({len(vehicles)} found)")

        result: dict = {"vehicles": api.redact(vehicles), "per_vehicle": []}
        for vehicle in vehicles:
            data = await client.get_vehicle_data(vehicle["vin"])
            for name in api.VEHICLE_ENDPOINTS:
                if name in data["_errors"]:
                    print(f"FAIL {name}: {data['_errors'][name]}")
                elif profile.endpoint(name) is None:
                    print(f"SKIP {name} (disabled in profile)")
                elif data[name] is None:
                    print(f"WARN {name}: empty (car may be asleep)")
                else:
                    print(f"OK   {name}")
            masked = api.redact({k: v for k, v in data.items() if k != "_errors"})
            masked["_errors"] = data["_errors"]
            result["per_vehicle"].append(masked)

    _write_redacted(out, result)
    print(f"\nWrote {out} (identifying values masked). Skim it before sharing.")
    return 0


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--profile", default=str(DEFAULT_PROFILE))
    parser.add_argument("--username", help="myToyota Connect email (prompted if omitted)")
    parser.add_argument("--out", default=str(ROOT / "probe_output.json"))
    parser.add_argument("--check-hosts", action="store_true", help="no login; just test the hosts")
    parser.add_argument("--debug", action="store_true", help="show each login step (no values)")
    args = parser.parse_args()
    if args.debug:
        import logging
        logging.basicConfig(level=logging.WARNING, format="  %(message)s")
        logging.getLogger("toyota_au_api").setLevel(logging.DEBUG)

    profile = _load_profile(Path(args.profile))
    if args.check_hosts:
        raise SystemExit(asyncio.run(_check_hosts(profile)))
    username = args.username or input("myToyota Connect email: ").strip()
    raise SystemExit(asyncio.run(_run(profile, username, Path(args.out))))


if __name__ == "__main__":
    main()
