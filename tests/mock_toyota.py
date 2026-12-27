"""A small fake of the OneApp login + API gateway, following the Europe pattern."""

from __future__ import annotations

import base64
import hashlib
import json
from pathlib import Path

from aiohttp import web

REALM = "tmca-test"
API_KEY = "test-api-key"
GRAPHQL_API_KEY = "test-graphql-key"
GUID = "guid-0001"
VIN = "JTMABCDE1F2345678"
USER = "pg@example.com"
PASSWORD = "correct horse"
OTP = "123456"

PROFILE = {
    "auth_base_url": "https://auth.invalid",
    "realm": REALM,
    "client_id": "oneapp-au",
    "redirect_uri": "com.au.toyota.oneapp:/oauth2Callback",
    "api_base_url": "https://api.invalid",
    "api_key": API_KEY,
    "graphql_api_key": GRAPHQL_API_KEY,
    "code_challenge_method": "S256",
}

ELECTRIC = {
    "batteryLevel": 71,
    "chargingStatus": "charging",
    "evRange": {"unit": "km", "value": 312.5},
    "evRangeWithAc": {"unit": "mi", "value": 100},
    "remainingChargeTime": 95,
    "lastUpdateTimestamp": "2026-12-02T10:15:00Z",
}
STATUS = {
    "doors": {
        "driver": {"lockStatus": {"status": "locked"}, "openStatus": {"status": "closed"}},
        "rearBack": {"lockStatus": {"status": "unlocked"}, "openStatus": {"status": "open"}},
        "hood": {"openStatus": {"status": "closed"}},
    },
    "windows": {"driver": {"status": "weird-new-value"}},
}
LOCATION = {"vehicleLocation": {"latitude": -33.8688, "longitude": 151.2093}}
TELEMETRY = {"odometer": {"unit": "km", "value": 18250}}


# Response shapes recorded from a real Australian bZ4X (values replaced
# with realistic stand-ins). Used when FakeToyota(au=True).
AU = json.loads((Path(__file__).parent / "au_shapes.json").read_text())


def _jwt(claims: dict) -> str:
    body = base64.urlsafe_b64encode(json.dumps(claims).encode()).rstrip(b"=").decode()
    return f"e30.{body}.sig"


class FakeToyota:
    """State + aiohttp app."""

    def __init__(
        self,
        require_otp: bool = False,
        failing: tuple[str, ...] = (),
        soft_reject: bool = False,
        extra_callback: dict | None = None,
        au: bool = False,
        reject_other_generations: bool = False,
    ) -> None:
        self.au = au
        self.reject_other_generations = reject_other_generations
        self.require_otp = require_otp
        self.failing = set(failing)
        self.soft_reject = soft_reject  # re-present the login page instead of 401
        self.extra_callback = extra_callback
        self.password_posts = 0
        self.refresh_status = 0  # non-zero: token endpoint answers this to refresh
        self.redirect_to: str | None = None  # 307 every request here
        self.seen_at_sink: list[dict] = []
        self.vehicles_payload = None
        self.valid_access = {"at-1"}
        self.valid_refresh = "rt-1"
        self.challenge: str | None = None
        self.counts: dict[str, int] = {}
        self.full_logins = 0
        self.refreshes = 0
        self.graphql_calls = 0
        self.graphql_headers: dict[str, str] = {}
        self.graphql_body = ""
        self.graphql_vehicle: dict | None = None
        self.graphql_status = 200
        self.graphql_error: dict | None = None

    @web.middleware
    async def _maybe_redirect(self, request: web.Request, handler):
        if request.path == "/sink":
            self.seen_at_sink.append(
                {"headers": dict(request.headers), "body": await request.text()}
            )
            return web.json_response({})
        if self.redirect_to:
            raise web.HTTPTemporaryRedirect(self.redirect_to)
        return await handler(request)

    def app(self) -> web.Application:
        app = web.Application(middlewares=[self._maybe_redirect])
        async def _sink(r): return web.json_response({})
        app.router.add_route("*", "/sink", _sink)
        realm = f"/realms/root/realms/{REALM}"
        app.router.add_post(f"/json{realm}/authenticate", self.authenticate)
        app.router.add_get(f"/oauth2{realm}/authorize", self.authorize)
        app.router.add_post(f"/oauth2{realm}/access_token", self.token)
        app.router.add_get("/v2/vehicle/guid", self.vehicles)
        for name, payload in (
            ("/v1/vehicle/electric/status", ELECTRIC),
            ("/v1/vehicle/status", STATUS),
            ("/v1/location", LOCATION),
            ("/v3/telemetry", TELEMETRY),
        ):
            app.router.add_get(name, self._vehicle_handler(name, payload))
        app.router.add_post("/graphql", self.graphql)
        return app

    @staticmethod
    def _cb(kind: str, prompt: str) -> dict:
        return {
            "type": kind,
            "output": [{"name": "prompt", "value": prompt}],
            "input": [{"name": "IDToken1", "value": ""}],
        }

    async def authenticate(self, request: web.Request) -> web.Response:
        body = await request.json()
        if request.query.get("authIndexValue") != "oneapp":
            return web.json_response({"message": "bad service"}, status=400)
        if request.query.get("ui_locales") != "en-AU":
            return web.json_response(
                {"callbacks": [self._cb("TextOutputCallback", "Invalid UI Locale provided")]}
            )
        callbacks = body.get("callbacks")
        login_page = {
            "authId": "a1",
            "callbacks": [
                self._cb("NameCallback", "User Name"),
                self._cb("PasswordCallback", "Password"),
            ],
        }
        if self.extra_callback:
            login_page["callbacks"].append(self.extra_callback)
        if not callbacks:
            return web.json_response(login_page)
        values = {c["output"][0]["value"]: c["input"][0]["value"] for c in callbacks}
        otp_cb = {"authId": "a2", "callbacks": [self._cb("PasswordCallback", "One Time Password")]}
        if "One Time Password" in values:
            if values["One Time Password"] == OTP:
                return web.json_response({"tokenId": "sso-1"})
            return web.json_response(otp_cb)
        if "Password" in values:
            self.password_posts += 1
        if values.get("User Name") != USER or values.get("Password") != PASSWORD:
            if self.soft_reject:
                return web.json_response(login_page)
            return web.json_response({"code": 401, "message": "Authentication Failed"}, status=401)
        if self.require_otp:
            return web.json_response(otp_cb)
        return web.json_response({"tokenId": "sso-1"})

    async def authorize(self, request: web.Request) -> web.Response:
        if "iPlanetDirectoryPro=sso-1" not in request.headers.get("Cookie", ""):
            return web.Response(status=401)
        q = request.query
        if q.get("client_id") != PROFILE["client_id"] or q.get("code_challenge_method") != "S256":
            return web.Response(status=400)
        self.challenge = q["code_challenge"]
        raise web.HTTPFound(f"{q['redirect_uri']}?code=code-1&iss=x")

    async def token(self, request: web.Request) -> web.Response:
        form = await request.post()
        if form["grant_type"] == "authorization_code":
            digest = hashlib.sha256(form["code_verifier"].encode()).digest()
            expected = base64.urlsafe_b64encode(digest).rstrip(b"=").decode()
            if form["code"] != "code-1" or expected != self.challenge:
                return web.json_response({"error": "invalid_grant"}, status=400)
            self.full_logins += 1
        elif form["grant_type"] == "refresh_token":
            if self.refresh_status:
                return web.json_response({"error": "temporarily_unavailable"}, status=self.refresh_status)
            if form["refresh_token"] != self.valid_refresh:
                return web.json_response({"error": "invalid_grant"}, status=400)
            self.refreshes += 1
        else:
            return web.json_response({"error": "unsupported"}, status=400)
        access = f"at-{self.full_logins + self.refreshes + 1}"
        self.valid_access = {access}
        return web.json_response(
            {
                "access_token": access,
                "refresh_token": self.valid_refresh,
                "id_token": _jwt({"uuid": GUID, "email": USER}),
                "expires_in": 3600,
            }
        )

    def _check(self, request: web.Request, need_vin: bool) -> web.Response | None:
        h = request.headers
        if h.get("Authorization", "").removeprefix("Bearer ") not in self.valid_access:
            return web.json_response({"message": "expired"}, status=401)
        if h.get("x-api-key") != API_KEY or h.get("x-guid") != GUID or h.get("x-region") != "AU":
            return web.json_response({"message": "forbidden"}, status=403)
        if need_vin and h.get("vin") != VIN:
            return web.json_response({"message": "invalid guid and vin mapping"}, status=403)
        return None

    async def vehicles(self, request: web.Request) -> web.Response:
        if err := self._check(request, need_vin=False):
            return err
        payload = self.vehicles_payload
        if payload is None and self.au:
            payload = [AU["VEHICLE_AU"]]
        if payload is None:
            payload = [{"vin": VIN, "nickName": "Bee Zed", "carModelName": "bZ4X",
                        "generation": "21MM", "brand": "T"}]
        return web.json_response({"status": {"messages": []}, "payload": payload})

    def _vehicle_handler(self, name: str, payload: dict):
        async def handler(request: web.Request) -> web.Response:
            self.counts[name] = self.counts.get(name, 0) + 1
            if err := self._check(request, need_vin=True):
                return err
            if self.reject_other_generations:
                gen = request.headers.get("x-generation") or request.headers.get("generation") or ""
                if gen and gen != "21MM":
                    if "telemetry" in name:
                        return web.json_response(
                            {
                                "message": "getOdometerDetailsByVin.generation: invalid generation",
                                "code": "1003",
                            },
                            status=400,
                        )
                    if "electric" in name:
                        return web.json_response(
                            {"message": "ONE-RES-10015", "code": "ONE-RES-10015"}, status=500
                        )
                    return web.json_response(
                        {
                            "message": "Response failed for Get Vehicle Status.",
                            "code": "ONE-RR-20028",
                        },
                        status=500,
                    )
            if name == "/v1/vehicle/electric/status" and request.headers.get("x-generation") != "21MM":
                return web.json_response({"message": "Required request header 'x-generation'"}, status=500)
            if name == "/v3/telemetry" and request.headers.get("generation") != "21MM":
                return web.json_response({"error": "Bad Request"}, status=400)
            if name in self.failing:
                return web.json_response(
                    {"message": f"no subscription for {VIN} Bearer abc.def.ghi"}, status=404
                )
            if self.au:
                body = {
                    "/v1/vehicle/electric/status": AU["ELECTRIC_AU"],
                    "/v3/telemetry": AU["TELEMETRY_AU"],
                    "/v1/vehicle/status": AU["STATUS_AU"],
                }.get(name)
                if body is None:
                    return web.json_response({"message": "Missing Authentication Token"}, status=500)
                return web.json_response({"status": {"messages": []}, "payload": body})
            return web.json_response({"status": {"messages": []}, "payload": payload})

        return handler

    async def graphql(self, request: web.Request) -> web.Response:
        self.graphql_calls += 1
        self.graphql_headers = {key: value for key, value in request.headers.items()}
        self.graphql_body = await request.text()
        if request.headers.get("Authorization", "").removeprefix("Bearer ") not in self.valid_access:
            return web.json_response({"errors": [{"message": "expired"}]}, status=401)
        if request.headers.get("x-guid") != GUID or request.headers.get("x-resolver-api-key") != API_KEY:
            return web.json_response({"errors": [{"message": "forbidden"}]}, status=403)
        if request.headers.get("x-api-key") != GRAPHQL_API_KEY:
            return web.json_response({"errors": [{"message": "bad api key"}]}, status=403)
        if self.graphql_status != 200:
            return web.json_response(
                self.graphql_error or {"message": "nope"}, status=self.graphql_status
            )
        return web.json_response({"data": {"getVehicleStatus": self.graphql_vehicle or {}}})
