"""Async read-only client for Toyota "OneApp" connected-services APIs.

Deliberately free of Home Assistant imports so tools/probe.py can use it
stand-alone. Hosts and paths live in a ``Profile``. 24MM and 26BEV cars are
read with the app's GetVehicleStatus GraphQL query; older cars stay on the
REST routes.

The request/login pattern follows the open-source Europe client (pytoyoda,
MIT): ForgeRock callback login -> OAuth2 authorisation code -> bearer token,
then an API gateway that wants an API key, the account GUID and a VIN header.

Security rules this module keeps:
* the password is submitted at most once per login attempt;
* no request follows a redirect;
* response bodies never go into exception text, only a scrubbed short message;
* unknown login prompts stop the login rather than being guessed at.
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import hmac
import json
import logging
import re
import secrets
import time
from dataclasses import MISSING, dataclass, field, fields
from typing import Any, Callable
from urllib.parse import parse_qs, urlencode, urlsplit
from uuid import NAMESPACE_URL, uuid4, uuid5

import aiohttp

# tools/probe.py loads this file by path, so the sibling module is not a package then.
if __package__:
    from .graphql import (
        GET_VEHICLE_STATUS,
        device_timezone,
        is_phev,
        map_vehicle_status,
        rest_rejected_generation,
        uses_graphql,
    )
else:
    import importlib.util
    from pathlib import Path

    _spec = importlib.util.spec_from_file_location(
        "toyota_au_graphql", Path(__file__).with_name("graphql.py")
    )
    assert _spec and _spec.loader
    _graphql = importlib.util.module_from_spec(_spec)
    _spec.loader.exec_module(_graphql)
    GET_VEHICLE_STATUS = _graphql.GET_VEHICLE_STATUS
    device_timezone = _graphql.device_timezone
    is_phev = _graphql.is_phev
    map_vehicle_status = _graphql.map_vehicle_status
    rest_rejected_generation = _graphql.rest_rejected_generation
    uses_graphql = _graphql.uses_graphql

_LOGGER = logging.getLogger(__name__)

PLACEHOLDER = "FILL_IN"

DEFAULT_ENDPOINTS: dict[str, str | None] = {
    "vehicles": "/v2/vehicle/guid",
    "status": "/v1/vehicle/status",
    "electric": "/v1/vehicle/electric/status",
    "location": "/v1/location",
    "telemetry": "/v3/telemetry",
}
VEHICLE_ENDPOINTS = ("status", "electric", "location", "telemetry")

_USERNAME_PROMPT = re.compile(r"user ?name|e-?mail|login|user ?id", re.I)
_PASSWORD_PROMPT = re.compile(r"^\s*(enter )?(your )?password\s*:?\s*$", re.I)
_OTP_PROMPT = re.compile(
    r"one.?time|otp|passcode|verification|\bcode\b|\bpin\b|token|sms|authenticator", re.I
)
_LOCALE_PROMPT = re.compile(r"^\s*(ui_locales|ui locale)\s*$", re.I)
_BAD_CREDENTIALS = re.compile(
    r"user not found|invalid (credentials|password|username|user ?name or password)"
    r"|incorrect|authentication failed|account (is )?locked|user locked",
    re.I,
)
_HOST = re.compile(r"^[a-z0-9]([a-z0-9.-]*[a-z0-9])?$")
_ENDPOINT = re.compile(r"^/[A-Za-z0-9/_.\-]*$")
_HEADER_NAME = re.compile(r"^[A-Za-z0-9!#$%&'*+.^_`|~-]+$")
_RESERVED_HEADERS = {
    "authorization", "cookie", "host", "vin", "guid", "x-guid", "content-length",
    "x-api-key", "api_key",
}
_MAX_LOGIN_STEPS = 8
_AUTO_LOGIN_MIN_INTERVAL_S = 30 * 60
_RETRY_BACKOFF_S = (2, 4)
_TIMEOUT = aiohttp.ClientTimeout(total=45)

AUTH_KEYS = ("auth_base_url", "realm")
SERVICE_KEYS = ("realm", "auth_service")
AUTHORIZE_KEYS = ("client_id", "redirect_uri", "scope", "sso_cookie")
TOKEN_KEYS = ("client_secret", "code_challenge_method", "client_id")
GATEWAY_KEYS = ("api_key", "region", "brand", "extra_headers")
GRAPHQL_KEYS = ("graphql_api_key", "graphql_base_url")


# --------------------------------------------------------------------- errors


class ToyotaError(Exception):
    """Base error. ``stage`` and ``keys`` say where it failed and what to check."""

    def __init__(self, message: str, stage: str = "", keys: tuple[str, ...] = ()) -> None:
        super().__init__(message)
        self.stage = stage
        self.keys = keys

    @property
    def detail(self) -> str:
        """One line fit for a dialog: stage, message, profile keys to check."""
        text = f"{self.stage}: {self}" if self.stage else str(self)
        if self.keys:
            text += f". Check: {', '.join(self.keys)}"
        return text


class ProfileError(ToyotaError, ValueError):
    """The region profile is incomplete or malformed."""


class AuthError(ToyotaError):
    """Login or token refresh failed."""

    def __init__(
        self, message: str, stage: str = "login", keys: tuple[str, ...] = (), status: int = 0
    ) -> None:
        super().__init__(message, stage, keys)
        self.status = status


class InvalidAuth(AuthError):
    """Username or password rejected."""


class OtpRequired(AuthError):
    """The login flow is waiting for a one-time code."""

    def __init__(self, prompt: str) -> None:
        super().__init__("One-time code required", "login")
        self.prompt = scrub_text(prompt)[:80]


class ApiError(ToyotaError):
    """The API gateway returned an error."""

    def __init__(self, status: int, body: str, endpoint: str, keys: tuple[str, ...] = ()) -> None:
        message = f"HTTP {status}"
        if hint := safe_message(body):
            message += f" ({hint})"
        if not keys:
            keys = (
                ("api_base_url", f"endpoints ({endpoint})") if status == 404
                else GATEWAY_KEYS if status in (400, 401, 403)
                else ()
            )
        super().__init__(message, endpoint, keys)
        self.status = status
        self.body = body  # never logged above DEBUG, never put in str()
        self.endpoint = endpoint


# ------------------------------------------------------------------ scrubbing

_SCRUBBERS = (
    (re.compile(r"eyJ[\w-]+\.[\w-]+\.[\w-]+"), "<jwt>"),
    (re.compile(r"(?i)bearer\s+\S+"), "Bearer <token>"),
    (re.compile(r"[\w.+-]+@[\w-]+(\.[\w-]+)+"), "<email>"),
    (re.compile(r"\b(?=[A-Z0-9]*\d)(?=[A-Z0-9]*[A-Z])[A-HJ-NPR-Z0-9]{17}\b"), "<vin>"),
    (re.compile(r"\b[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}\b"), "<uuid>"),
    (re.compile(r"[A-Za-z0-9_\-+/=]{24,}"), "<opaque>"),
    (re.compile(r"-?\d{1,3}\.\d{4,}"), "<coord>"),
)


def scrub_text(text: Any) -> str:
    """Strip tokens, emails, VINs, ids and coordinates out of free text."""
    out = str(text)
    for pattern, replacement in _SCRUBBERS:
        out = pattern.sub(replacement, out)
    return out


def safe_message(body: str) -> str:
    """A short, scrubbed error hint from a response body (never the body itself)."""
    try:
        data = json.loads(body)
    except (TypeError, ValueError):
        return ""
    found: list[str] = []

    def walk(node: Any, depth: int = 0) -> None:
        if depth > 4 or len(found) >= 3:
            return
        if isinstance(node, dict):
            for key, value in node.items():
                if isinstance(value, (str, int)) and not isinstance(value, bool) and re.fullmatch(
                    r"(?i)message|error|error_description|description|detailedDescription|code|responseCode|reason",
                    str(key),
                ):
                    found.append(str(value))
                else:
                    walk(value, depth + 1)
        elif isinstance(node, list):
            for item in node[:3]:
                walk(item, depth + 1)

    walk(data)
    return scrub_text("; ".join(found[:3]))[:160]


_KEEP_STRING_KEYS = re.compile(
    r"(?i)(status|state|unit|type|mode|result|code|category|fuel|brand|region|method|event)"
)
_SENSITIVE_KEYS = re.compile(
    r"(?i)(^vin|vin$|imei|guid|uuid|token|mail|phone|mobile|msisdn|iccid|imsi|name|dob|birth"
    r"|plate|rego|registration|licen|post|zip|suburb|street|city|address|id$|^sub$|serial"
    r"|password|secret|key|authorization|cookie|signature|contract)"
)
_LOCATION_KEYS = re.compile(
    r"(?i)(lat|lon|lng|coord|position|geo|location|point|altitude|heading|bearing)"
)
_STATUS_WORDS = {"open", "opened", "closed", "close", "ajar", "locked", "lock", "unlocked", "unlock", "on", "off"}
_TIMESTAMP = re.compile(r"^\d{4}-\d\d-\d\dT[\d:.]+(Z|[+-]\d\d:?\d\d)?$")
_ENUM_VALUE = re.compile(r"^[A-Za-z][A-Za-z0-9_\-]{0,30}$")


def redact(value: Any, _key: str = "", _located: bool = False) -> Any:
    """Shape-preserving mask: keys and types survive, identifying values do not.

    Strings are masked unless they sit under a status-like key and look like an
    enum, or are timestamps. Numbers survive unless they sit under a sensitive
    or location-like key (at any depth).
    """
    sensitive = bool(_SENSITIVE_KEYS.search(_key))
    located = _located or bool(_LOCATION_KEYS.search(_key))
    if isinstance(value, dict):
        return {str(k): redact(v, str(k), located) for k, v in value.items()}
    if isinstance(value, list):
        return [redact(v, _key, located) for v in value]
    if value is None or isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return 0 if (sensitive or located) else value
    text = str(value)
    if sensitive or located:
        return "<redacted>"
    if _TIMESTAMP.match(text):
        return text
    if _key in ("category", "section") and re.fullmatch(r"[A-Za-z][A-Za-z ]{0,29}", text):
        return text
    if _key == "value" and text.strip().lower() in _STATUS_WORDS:
        return text
    if _KEEP_STRING_KEYS.search(_key) and _ENUM_VALUE.match(text) and scrub_text(text) == text:
        return text
    return f"<str:{len(text)}>"


def redact_profile(raw: dict[str, Any]) -> dict[str, Any]:
    """Profile for diagnostics: hosts and paths stay, keys/secrets/headers go."""
    out: dict[str, Any] = {}
    for key, value in raw.items():
        if key in ("api_key", "client_secret", "graphql_api_key") and value:
            out[key] = "<redacted>"
        elif key == "extra_headers" and isinstance(value, dict):
            out[key] = {name: "<redacted>" for name in value}
        else:
            out[key] = value
    return out


# -------------------------------------------------------------------- profile


def _check_url(key: str, value: Any) -> str:
    if not isinstance(value, str):
        raise ProfileError(f"{key} must be a string")
    parts = urlsplit(value.strip())
    try:
        port = parts.port
    except ValueError as err:
        raise ProfileError(f"{key} has an invalid port") from err
    host = (parts.hostname or "").lower()
    if (
        parts.scheme.lower() != "https"
        or not host
        or not _HOST.match(host)
        or "." not in host
        or parts.username is not None
        or parts.password is not None
        or parts.query
        or parts.fragment
        or "@" in parts.netloc
        or not re.fullmatch(r"/?[A-Za-z0-9/_.\-]*", parts.path)
    ):
        raise ProfileError(
            f"{key} must be a plain https://host[/path] URL (no credentials, query or fragment)"
        )
    return f"https://{host}{f':{port}' if port else ''}{parts.path.rstrip('/')}"


@dataclass(frozen=True)
class Profile:
    """Everything that differs between Toyota regions."""

    auth_base_url: str
    realm: str
    client_id: str
    redirect_uri: str
    api_base_url: str
    api_key: str
    graphql_api_key: str
    auth_service: str = "oneapp"
    client_secret: str | None = None
    scope: str = "openid profile write"
    code_challenge_method: str = "plain"
    sso_cookie: str = "iPlanetDirectoryPro"
    guid_claim: str = "uuid"
    region: str = "AU"
    locale: str = "en-AU"
    app_id: str = "com.au.toyota.oneapp"
    remember_device: bool = True
    brand: str = "T"
    app_version: str = "13.6.0"
    user_agent: str = "okhttp/4.10.0"
    graphql_base_url: str = "https://api.telematicsct.com.au"
    endpoints: dict[str, str | None] = field(default_factory=dict)
    extra_headers: dict[str, str] = field(default_factory=dict)

    @classmethod
    def from_dict(cls, raw: Any) -> Profile:
        """Validate and build a profile. Keys starting with '_' are comments."""
        if not isinstance(raw, dict):
            raise ProfileError("Profile must be a JSON object")
        data = {k: v for k, v in raw.items() if not str(k).startswith("_")}
        known = {f.name for f in fields(cls)}
        if unknown := sorted(set(data) - known):
            raise ProfileError(f"Unknown profile keys: {', '.join(unknown)}")
        required = [
            f.name for f in fields(cls) if f.default is MISSING and f.default_factory is MISSING
        ]
        if missing := [k for k in required if not data.get(k)]:
            raise ProfileError(f"Missing profile keys: {', '.join(missing)}")
        if unfilled := sorted(
            k for k, v in data.items() if isinstance(v, str) and PLACEHOLDER in v
        ):
            raise ProfileError(f"Still set to {PLACEHOLDER}: {', '.join(unfilled)}")

        for key, value in data.items():
            if key in ("endpoints", "extra_headers"):
                if not isinstance(value, dict):
                    raise ProfileError(f"{key} must be a JSON object")
            elif key == "client_secret":
                if value is not None and not isinstance(value, str):
                    raise ProfileError("client_secret must be a string or null")
            elif key == "remember_device":
                if not isinstance(value, bool):
                    raise ProfileError("remember_device must be true or false")
            elif not isinstance(value, str):
                raise ProfileError(f"{key} must be a string")
            if isinstance(value, str) and re.search(r"[\x00-\x1f\x7f]", value):
                raise ProfileError(f"{key} contains control characters")

        data["auth_base_url"] = _check_url("auth_base_url", data["auth_base_url"])
        data["api_base_url"] = _check_url("api_base_url", data["api_base_url"])
        if "graphql_base_url" in data:
            data["graphql_base_url"] = _check_url("graphql_base_url", data["graphql_base_url"])
        if not re.fullmatch(r"[A-Za-z0-9_.\-]+", data["realm"]):
            raise ProfileError("realm must be a single path segment")
        if data.get("code_challenge_method", "plain") not in ("plain", "S256"):
            raise ProfileError("code_challenge_method must be 'plain' or 'S256'")
        if not re.fullmatch(r"[A-Za-z0-9_.\-]+", data.get("sso_cookie", "x")):
            raise ProfileError("sso_cookie must be a plain cookie name")

        endpoints = data.get("endpoints", {})
        if bad := sorted(set(endpoints) - set(DEFAULT_ENDPOINTS)):
            raise ProfileError(f"Unknown endpoint names: {', '.join(bad)}")
        for name, path in endpoints.items():
            if path is None:
                continue
            if not isinstance(path, str) or not _ENDPOINT.match(path) or path.startswith("//"):
                raise ProfileError(
                    f"endpoints.{name} must be a path starting with '/' (letters, digits, / _ . -)"
                )
        if not {**DEFAULT_ENDPOINTS, **endpoints}.get("vehicles"):
            raise ProfileError("endpoints.vehicles cannot be disabled")

        for name, value in data.get("extra_headers", {}).items():
            if not isinstance(name, str) or not _HEADER_NAME.match(name):
                raise ProfileError(f"extra_headers: invalid header name {name!r}")
            if name.lower() in _RESERVED_HEADERS:
                raise ProfileError(f"extra_headers may not set {name}")
            if not isinstance(value, str) or re.search(r"[\x00-\x1f\x7f]", value):
                raise ProfileError(f"extra_headers.{name} must be a plain string")
        return cls(**data)

    def endpoint(self, name: str) -> str | None:
        """Path for a logical endpoint; None means disabled for this region."""
        return {**DEFAULT_ENDPOINTS, **self.endpoints}.get(name)

    @property
    def auth_host(self) -> str:
        return urlsplit(self.auth_base_url).netloc

    @property
    def api_host(self) -> str:
        return urlsplit(self.api_base_url).netloc

    @property
    def _realm_path(self) -> str:
        return f"realms/root/realms/{self.realm}"

    @property
    def authenticate_url(self) -> str:
        query = urlencode({"authIndexType": "service", "authIndexValue": self.auth_service})
        return f"{self.auth_base_url}/json/{self._realm_path}/authenticate?{query}"

    @property
    def authorize_url(self) -> str:
        return f"{self.auth_base_url}/oauth2/{self._realm_path}/authorize"

    @property
    def token_url(self) -> str:
        return f"{self.auth_base_url}/oauth2/{self._realm_path}/access_token"

    @property
    def discovery_url(self) -> str:
        return f"{self.auth_base_url}/oauth2/{self._realm_path}/.well-known/openid-configuration"


def _jwt_claims(token: str) -> dict[str, Any]:
    """Decode a JWT body without verifying it.

    Only the account id is read, and only to echo back as a request header; the
    token came straight from the token endpoint over TLS.
    """
    try:
        body = token.split(".")[1]
        body += "=" * (-len(body) % 4)
        claims = json.loads(base64.urlsafe_b64decode(body))
    except (IndexError, ValueError, AttributeError) as err:
        raise AuthError("Could not decode id_token", "token") from err
    if not isinstance(claims, dict):
        raise AuthError("id_token body is not an object", "token")
    return claims


def new_cookie_jar() -> aiohttp.DummyCookieJar:
    """The client passes the one cookie it needs explicitly; store nothing."""
    return aiohttp.DummyCookieJar()


# --------------------------------------------------------------------- client


class ToyotaClient:
    """Read-only client. One instance per account."""

    def __init__(
        self,
        session: aiohttp.ClientSession,
        profile: Profile,
        username: str,
        password: str,
        refresh_token: str | None = None,
        guid: str | None = None,
        on_tokens: Callable[[str, str], None] | None = None,
    ) -> None:
        self._session = session
        self._profile = profile
        self._username = username
        self._password = password
        self._refresh_token = refresh_token
        self._guid = guid
        self._on_tokens = on_tokens
        self._access_token: str | None = None
        self._expires_at = 0.0
        self._pending: dict[str, Any] | None = None
        self._password_sent = False
        self._last_auto_login = float("-inf")
        self._vehicle_meta: dict[str, dict[str, str]] = {}
        self._remaining_attempts: str | None = None
        self._lock = asyncio.Lock()

    @property
    def refresh_token(self) -> str | None:
        return self._refresh_token

    @property
    def guid(self) -> str | None:
        return self._guid

    @property
    def profile(self) -> Profile:
        return self._profile

    # ---------------------------------------------------------------- login

    async def login(self, otp: str | None = None) -> None:
        """Full username/password login.

        Raises OtpRequired when the server asks for a one-time code; call
        again with ``otp`` to continue the same login attempt.
        """
        if self._pending is not None and otp is not None:
            data = self._pending
        else:
            data = {}
            self._password_sent = False
        self._pending = None

        token_id: str | None = None
        for _ in range(_MAX_LOGIN_STEPS):
            if "callbacks" in data:
                otp = self._answer_callbacks(data, otp)
            status, text, _ = await self._send(
                "POST",
                self._profile.authenticate_url,
                "login",
                ("auth_base_url",),
                json=data,
                # The AU sign-in tree rejects the opening request unless it
                # carries the display language.
                params={"ui_locales": self._profile.locale, "locale": self._profile.locale},
                headers={
                    "Accept-API-Version": "resource=2.1, protocol=1.0",
                    "Accept-Language": self._profile.locale,
                },
            )
            if status in (401, 403):
                if self._password_sent:
                    raise InvalidAuth(self._rejected_message(), "login", status=status)
                raise AuthError(
                    f"Login host refused the request before asking for credentials (HTTP {status})",
                    "login", SERVICE_KEYS, status,
                )
            if status == 429 or status >= 500:
                raise ToyotaError(f"Login host temporarily unavailable (HTTP {status})", "login")
            if status != 200:
                raise AuthError(f"HTTP {status}", "login", AUTH_KEYS, status)
            try:
                data = json.loads(text)
            except ValueError as err:
                raise AuthError("Login host returned non-JSON", "login", AUTH_KEYS) from err
            if not isinstance(data, dict):
                raise AuthError("Malformed login step", "login", AUTH_KEYS)
            if token_id := data.get("tokenId"):
                break
        if not isinstance(token_id, str) or not token_id:
            raise AuthError(f"Login did not complete in {_MAX_LOGIN_STEPS} steps", "login")

        method = self._profile.code_challenge_method
        if method == "S256":
            verifier = secrets.token_urlsafe(48)
            digest = hashlib.sha256(verifier.encode()).digest()
            challenge = base64.urlsafe_b64encode(digest).rstrip(b"=").decode()
        else:
            verifier = challenge = "plain"
        status, _, location = await self._send(
            "GET",
            self._profile.authorize_url,
            "authorise",
            ("auth_base_url",),
            params={
                "client_id": self._profile.client_id,
                "scope": self._profile.scope,
                "response_type": "code",
                "redirect_uri": self._profile.redirect_uri,
                "code_challenge": challenge,
                "code_challenge_method": method,
                "ui_locales": self._profile.locale,
            },
            headers={"Cookie": f"{self._profile.sso_cookie}={token_id}"},
        )
        if status not in (302, 303) or not location:
            raise AuthError(f"HTTP {status}, expected a redirect", "authorise", AUTHORIZE_KEYS, status)
        query = parse_qs(urlsplit(location).query)
        if "code" not in query:
            reason = query.get("error_description", query.get("error", ["no code returned"]))[0]
            raise AuthError(scrub_text(reason)[:120], "authorise", AUTHORIZE_KEYS)

        await self._token_request(
            {
                "grant_type": "authorization_code",
                "code": query["code"][0],
                "redirect_uri": self._profile.redirect_uri,
                "client_id": self._profile.client_id,
                "code_verifier": verifier,
            }
        )

    def _answer_callbacks(self, data: dict[str, Any], otp: str | None) -> str | None:
        """Fill ForgeRock callbacks in place. Returns the unused otp, if any.

        Fails closed: a prompt that is not recognisably username, password or
        one-time code stops the login instead of being sent a credential.
        """
        callbacks = data["callbacks"]
        if not isinstance(callbacks, list):
            raise AuthError("Malformed login step", "login")
        if _LOGGER.isEnabledFor(logging.DEBUG):
            _LOGGER.debug(
                "Login step: %s",
                [
                    (
                        c.get("type"),
                        scrub_text(next((o.get("value") for o in c.get("output") or []
                                         if o.get("name") in ("prompt", "id", "message")), ""))[:40],
                    )
                    for c in callbacks if isinstance(c, dict)
                ],
            )
        for cb in callbacks:
            try:
                kind = str(cb.get("type", ""))
                outputs = cb.get("output") or [{}]
                prompt = str(outputs[0].get("value", ""))
                needs_input = kind in ("NameCallback", "PasswordCallback", "TextInputCallback")
                slot = cb["input"][0] if needs_input else None
            except (AttributeError, IndexError, KeyError, TypeError) as err:
                raise AuthError("Malformed login step", "login") from err
            if kind == "TextOutputCallback":
                if _BAD_CREDENTIALS.search(prompt):
                    raise InvalidAuth(scrub_text(prompt)[:120], "login")
                if re.search(r"invalid|error|failed|not allowed|unsupported", prompt, re.I):
                    raise AuthError(
                        f"Login server said: {scrub_text(prompt)[:120]}", "login", ("locale", "auth_service")
                    )
                continue
            if kind == "HiddenValueCallback":
                self._answer_hidden(cb)
                continue
            if kind == "BooleanAttributeInputCallback":
                if re.search(r"save device|remember", prompt, re.I):
                    try:
                        cb["input"][0]["value"] = bool(self._profile.remember_device)
                    except (IndexError, KeyError, TypeError) as err:
                        raise AuthError("Malformed login step", "login") from err
                continue
            if slot is None:
                # Choice/Confirmation/Hidden/etc: keep the server's default answer.
                continue
            if kind == "NameCallback" and _LOCALE_PROMPT.match(prompt):
                slot["value"] = self._profile.locale
                continue
            if kind != "NameCallback" and _PASSWORD_PROMPT.match(prompt):
                if self._password_sent:
                    # Same page again means the server rejected it. Never resend.
                    raise InvalidAuth(self._rejected_message(), "login")
                slot["value"] = self._password
                self._password_sent = True
            elif _OTP_PROMPT.search(prompt):
                if otp is None:
                    self._pending = data
                    raise OtpRequired(prompt)
                slot["value"], otp = otp, None
            elif kind == "NameCallback" or (
                kind == "TextInputCallback" and _USERNAME_PROMPT.search(prompt)
            ):
                # Only an email/username-looking NameCallback gets the username;
                # locale and other NameCallbacks keep the server's default value.
                if _USERNAME_PROMPT.search(prompt) or not prompt:
                    slot["value"] = self._username
                else:
                    _LOGGER.debug("Leaving login field %r at its default", prompt[:40])
            else:
                # Unknown field: never write a credential into it; leave default.
                _LOGGER.debug("Leaving unrecognised login field %r untouched", prompt[:40])
        return otp

    def _rejected_message(self) -> str:
        message = "Email or password rejected"
        if self._remaining_attempts is not None:
            message += f". Toyota says {self._remaining_attempts} attempt(s) remain before the account locks"
        return message

    def _answer_hidden(self, cb: dict[str, Any]) -> None:
        """Answer a HiddenValueCallback the way the app's sign-in screen does."""
        try:
            outputs = {o.get("name"): o.get("value") for o in cb.get("output") or []}
            slot = cb["input"][0]
        except (AttributeError, IndexError, KeyError, TypeError) as err:
            raise AuthError("Malformed login step", "login") from err
        key = str(outputs.get("id") or "")
        if key == "REMAINING_ATTEMPTS":
            value = str(outputs.get("value") or slot.get("value") or "").strip()
            self._remaining_attempts = value if value.isdigit() else None
            return
        if key == "devicePrint":
            slot["value"] = self._device_print()
        elif key == "ui_locales":
            slot["value"] = self._profile.locale
        elif key in ("USER_BLOCKED_REMAIN_MINUTES", "USER_BLOCKED_TIME") or (
            key == "ACCOUNT_STATUS" and outputs.get("value") == "USER_LOCKED"
        ):
            raise InvalidAuth("Toyota reports this account is temporarily locked", "login")
        elif not slot.get("value"):
            slot["value"] = "false"  # the app's "is this the Lexus app?" flag
        _LOGGER.debug("Answered hidden login field %r", key[:40])

    def _device_print(self) -> str:
        """Device description the app sends at sign-in. No location, no real
        hardware ids: a stable id derived from the account so Toyota sees one
        consistent 'device' rather than a new one every login."""
        hardware_id = str(uuid5(NAMESPACE_URL, f"toyota_au:{self._username.lower()}"))
        offset = time.strftime("%z")
        return json.dumps(
            {
                "appId": self._profile.app_id,
                "biometricEnabled": False,
                "deviceType": "Android",
                "emulator": "real",
                "hardwareId": hardware_id,
                "language": self._profile.locale,
                "model": "Home Assistant",
                "name": "Home Assistant toyota_au",
                "systemOS": "34",
                "timeZone": f"GMT{offset[:3]}:{offset[3:]}" if offset else "GMT+09:30",
            },
            separators=(",", ":"),
        )

    async def _token_request(self, form: dict[str, str]) -> None:
        headers = {}
        if self._profile.client_secret:
            pair = f"{self._profile.client_id}:{self._profile.client_secret}"
            headers["Authorization"] = "Basic " + base64.b64encode(pair.encode()).decode()
        status, text, _ = await self._send(
            "POST", self._profile.token_url, "token", ("auth_base_url",), data=form, headers=headers
        )
        if status != 200:
            message = f"HTTP {status}"
            if hint := safe_message(text):
                message += f" ({hint})"
            if status == 429 or status >= 500:
                raise ToyotaError(f"Token endpoint temporarily unavailable: {message}", "token")
            raise AuthError(message, "token", TOKEN_KEYS, status)
        try:
            tokens = json.loads(text)
        except ValueError as err:
            raise AuthError("Token endpoint returned non-JSON", "token", AUTH_KEYS) from err
        if not isinstance(tokens, dict) or not isinstance(tokens.get("access_token"), str):
            raise AuthError("Token response has no access_token", "token", TOKEN_KEYS)

        guid = self._guid
        if id_token := tokens.get("id_token"):
            claims = _jwt_claims(id_token)
            found = claims.get(self._profile.guid_claim) or claims.get("uuid") or claims.get("sub")
            if found:
                guid = str(found)
            elif not guid:
                raise AuthError(
                    f"No account id in id_token (claims present: {', '.join(sorted(claims))})",
                    "token", ("guid_claim",),
                )
        if not guid:
            raise AuthError("Token response has no id_token", "token", ("scope", "guid_claim"))

        try:
            lifetime = int(tokens.get("expires_in", 3600))
        except (TypeError, ValueError):
            lifetime = 3600
        self._access_token = tokens["access_token"]
        self._expires_at = time.monotonic() + max(lifetime - 60, 30)
        if isinstance(tokens.get("refresh_token"), str):
            self._refresh_token = tokens["refresh_token"]
        self._guid = guid
        if self._on_tokens and self._refresh_token:
            self._on_tokens(self._refresh_token, self._guid)

    async def _ensure_token(self, force: bool = False) -> None:
        async with self._lock:
            if not force and self._access_token and time.monotonic() < self._expires_at:
                return
            if self._refresh_token:
                try:
                    refresh_form = {
                        "grant_type": "refresh_token",
                        "refresh_token": self._refresh_token,
                        "client_id": self._profile.client_id,
                        "redirect_uri": self._profile.redirect_uri,
                    }
                    if self._profile.code_challenge_method == "plain":
                        refresh_form["code_verifier"] = "plain"
                    await self._token_request(refresh_form)
                    return
                except AuthError as err:
                    if err.status not in (400, 401):
                        # Outage, WAF or rate limit: not a reason to resend the password.
                        raise ToyotaError(
                            f"Token refresh unavailable ({err})", "token"
                        ) from err
                    _LOGGER.debug("Refresh token no longer accepted; doing a full login")
                    self._refresh_token = None
            # Unattended password logins are rate-limited to protect the account.
            now = time.monotonic()
            wait = _AUTO_LOGIN_MIN_INTERVAL_S - (now - self._last_auto_login)
            if wait > 0:
                raise ToyotaError(
                    f"Holding off automatic login for another {int(wait // 60) + 1} min", "login"
                )
            self._last_auto_login = now
            await self.login()

    # ------------------------------------------------------------- requests

    async def _send(
        self, method: str, url: str, stage: str, keys: tuple[str, ...], **kwargs: Any
    ) -> tuple[int, str, str]:
        """One request, never following redirects. Returns status, body, Location."""
        headers = {"User-Agent": self._profile.user_agent, **kwargs.pop("headers", {})}
        try:
            async with self._session.request(
                method, url, headers=headers, allow_redirects=False, timeout=_TIMEOUT, **kwargs
            ) as resp:
                return resp.status, await resp.text(), resp.headers.get("Location", "")
        except (aiohttp.ClientError, asyncio.TimeoutError) as err:
            host = urlsplit(url).netloc
            raise ToyotaError(
                f"Could not reach {host} ({type(err).__name__})", stage, keys
            ) from err

    def _headers(self, vin: str | None, endpoint: str = "") -> dict[str, str]:
        p = self._profile
        guid = self._guid or ""
        headers = dict(p.extra_headers)
        headers.update(
            {
                "x-api-key": p.api_key,
                "API_KEY": p.api_key,
                "x-guid": guid,
                "guid": guid,
                "x-client-ref": hmac.new(
                    p.app_version.encode(), guid.encode(), hashlib.sha256
                ).hexdigest(),
                "x-correlationid": str(uuid4()),
                "x-appversion": p.app_version,
                "x-channel": "ONEAPP",
                "x-brand": p.brand,
                "x-region": p.region,
                "x-user-region": p.region,
                "Authorization": f"Bearer {self._access_token}",
                "Accept": "application/json",
            }
        )
        if vin:
            headers["vin"] = vin
            meta = self._vehicle_meta.get(vin, {})
            generation = meta.get("generation")
            if generation and uses_graphql(generation):
                # 24MM and 26BEV. Status is GraphQL; a REST call for one of
                # these generations uses the app's per-endpoint header names.
                if "telemetry" in endpoint:
                    headers["generation"] = generation
                else:
                    headers["X-GENERATION"] = generation
                if "electric" in endpoint:
                    headers["X-REGION"] = p.region
                    headers["X-BRAND"] = p.brand
            elif generation:
                headers["x-generation"] = generation
                headers["generation"] = generation  # telemetry reads this name
            if brand := meta.get("brand"):
                headers["x-brand"] = brand
        return headers

    async def get(self, name: str, vin: str | None = None) -> Any:
        """GET a logical endpoint and return its payload (None if disabled)."""
        path = self._profile.endpoint(name)
        if not path:
            return None
        await self._ensure_token()
        url = f"{self._profile.api_base_url}{path}"
        reauthed = False
        attempt = 0
        while True:
            status, text, _ = await self._send(
                "GET", url, name, ("api_base_url",), headers=self._headers(vin, name)
            )
            if status in (200, 202):
                try:
                    body = json.loads(text) if text else {}
                except ValueError as err:
                    raise ToyotaError("Response was not JSON", name, ("api_base_url",)) from err
                return body.get("payload", body) if isinstance(body, dict) else body
            if 300 <= status < 400:
                raise ApiError(status, "", path, ("api_base_url",))
            if status == 401 and not reauthed:
                reauthed = True
                await self._ensure_token(force=True)
                continue
            # Toyota returns some request errors (missing header, unknown route)
            # as HTTP 500; retrying those only wastes time.
            permanent = status >= 500 and re.search(
                r"required request header|missing authentication token|bad request|not present",
                text, re.I,
            )
            if (status == 429 or status >= 500) and not permanent and attempt < len(_RETRY_BACKOFF_S):
                await asyncio.sleep(_RETRY_BACKOFF_S[attempt])
                attempt += 1
                continue
            _LOGGER.debug("%s -> HTTP %s: %s", path, status, scrub_text(text)[:300])
            raise ApiError(status, text, path)

    async def get_vehicles(self) -> list[dict[str, Any]]:
        payload = await self.get("vehicles")
        raw = payload
        if isinstance(payload, dict):
            payload = payload.get("vehicles") or payload.get("vehicleList") or [payload]
        if not isinstance(payload, list):
            payload = []
        vehicles = [
            v for v in (payload or []) if isinstance(v, dict) and isinstance(v.get("vin"), str) and v["vin"]
        ]
        for vehicle in vehicles:
            meta = {
                key: str(vehicle[key])
                for key in ("generation", "brand")
                if isinstance(vehicle.get(key), str) and vehicle[key]
            }
            if isinstance(vehicle.get("fuelType"), str) and vehicle["fuelType"]:
                meta["fuel_type"] = vehicle["fuelType"]
            if isinstance(vehicle.get("evVehicle"), bool):
                meta["ev_vehicle"] = "1" if vehicle["evVehicle"] else "0"
            self._vehicle_meta[vehicle["vin"]] = meta
        if not vehicles and raw:
            sample = raw[0] if isinstance(raw, list) and raw else raw
            keys = ", ".join(sorted(map(str, sample))[:12]) if isinstance(sample, dict) else type(sample).__name__
            raise ToyotaError(
                f"Vehicle list is not in the expected shape (keys seen: {keys})",
                "vehicles", ("endpoints.vehicles",),
            )
        return vehicles

    async def get_vehicle_data(self, vin: str) -> dict[str, Any]:
        """Fetch status for one vehicle.

        24MM and 26BEV cars (the 2026 RAV4 PHEV among them) are not on the
        REST status, electric or telemetry routes. One GraphQL query supplies
        all three. If REST rejects some other generation the same way, the
        same query is tried once.
        """
        generation = self._vehicle_meta.get(vin, {}).get("generation", "")
        if uses_graphql(generation):
            _LOGGER.debug("Generation %s uses GraphQL vehicle status", generation)
            return await self._get_vehicle_data_graphql(vin)
        out = await self._get_vehicle_data_rest(vin)
        if (
            generation
            and rest_rejected_generation(out["_errors"])
            and all(out.get(name) is None for name in ("status", "electric", "telemetry"))
        ):
            _LOGGER.info(
                "REST rejected generation %s; reading vehicle status from GraphQL",
                generation,
            )
            graphql = await self._get_vehicle_data_graphql(vin)
            if any(graphql.get(name) is not None for name in ("status", "electric", "telemetry")):
                return graphql
            graphql["_errors"] = {**out["_errors"], **graphql["_errors"]}
            return graphql
        return out

    async def _get_vehicle_data_rest(self, vin: str) -> dict[str, Any]:
        """Fetch every enabled per-vehicle REST endpoint; failures are collected."""
        out: dict[str, Any] = {"_errors": {}}
        for name in VEHICLE_ENDPOINTS:
            try:
                out[name] = await self.get(name, vin)
            except AuthError:
                raise
            except ToyotaError as err:
                if err.stage in ("login", "token"):
                    raise
                out[name] = None
                out["_errors"][name] = err.detail
        return out

    def _graphql_headers(self, vin: str) -> dict[str, str]:
        """Headers BasicInterceptor adds, plus the account bearer.

        Enigma overwrites the two API keys and adds a DPoP proof on a real
        phone. Those per-device keys are not available here.
        """
        p = self._profile
        guid = self._guid or ""
        headers = dict(p.extra_headers)
        headers.update(
            {
                "Content-Type": "application/json",
                "Accept": "application/json",
                "X-LOCALE": p.locale,
                "X-APPBRAND": p.brand,
                "X-OSVERSION": "14",
                "X-APPVERSION": p.app_version,
                "X-OSNAME": "Android",
                "X-DEVICE-TIMEZONE": device_timezone(),
                "x-channel": "ONEAPP",
                "x-guid": guid,
                "x-api-key": p.graphql_api_key,
                "x-resolver-api-key": p.api_key,
                "x-deviceid": str(uuid5(NAMESPACE_URL, f"toyota_au:{self._username.lower()}")),
                "vin": vin,
                "Authorization": f"Bearer {self._access_token}",
            }
        )
        return headers

    def _raise_graphql(self, status: int, text: str) -> None:
        err = ApiError(status or 400, text, "/graphql", GRAPHQL_KEYS)
        if re.search(r"dpop", text, re.I):
            raise ToyotaError(
                f"{err}. 24MM status also expects a phone DPoP proof, which needs "
                "Play Integrity on the official app.",
                "/graphql",
                GRAPHQL_KEYS,
            )
        raise err

    async def _get_vehicle_data_graphql(self, vin: str) -> dict[str, Any]:
        """POST GetVehicleStatus and map it onto the REST-shaped payloads."""
        out: dict[str, Any] = {"_errors": {}, "location": None, "status": None, "electric": None, "telemetry": None}
        try:
            vehicle = await self._graphql_status(vin)
            meta = self._vehicle_meta.get(vin, {})
            mapped = map_vehicle_status(
                vehicle,
                phev=is_phev(meta.get("fuel_type"), meta.get("ev_vehicle") == "1"),
            )
        except AuthError:
            raise
        except ToyotaError as err:
            if err.stage in ("login", "token"):
                raise
            out["_errors"]["status"] = err.detail
            return out
        if all(mapped.get(name) is None for name in ("status", "electric", "telemetry")):
            out["_errors"]["status"] = ToyotaError(
                "GraphQL status had no usable fields", "/graphql"
            ).detail
            return out
        out.update(mapped)
        return out

    async def _graphql_status(self, vin: str) -> dict[str, Any]:
        await self._ensure_token()
        url = f"{self._profile.graphql_base_url}/graphql"
        body = {
            "operationName": "GetVehicleStatus",
            "query": GET_VEHICLE_STATUS,
            "variables": {"vin": vin},
        }
        reauthed = False
        attempt = 0
        while True:
            status, text, _ = await self._send(
                "POST",
                url,
                "/graphql",
                GRAPHQL_KEYS,
                headers=self._graphql_headers(vin),
                json=body,
            )
            if status in (200, 202):
                try:
                    payload = json.loads(text) if text else {}
                except ValueError as err:
                    raise ToyotaError("Response was not JSON", "/graphql", GRAPHQL_KEYS) from err
                if not isinstance(payload, dict):
                    raise ToyotaError("Response was not JSON", "/graphql", GRAPHQL_KEYS)
                data = payload.get("data")
                vehicle = data.get("getVehicleStatus") if isinstance(data, dict) else None
                if isinstance(vehicle, dict):
                    return vehicle
                if not reauthed and _graphql_unauthorised(payload):
                    reauthed = True
                    await self._ensure_token(force=True)
                    continue
                self._raise_graphql(status, text)
            if status == 401 and not reauthed:
                reauthed = True
                await self._ensure_token(force=True)
                continue
            if (status == 429 or status >= 500) and attempt < len(_RETRY_BACKOFF_S):
                await asyncio.sleep(_RETRY_BACKOFF_S[attempt])
                attempt += 1
                continue
            _LOGGER.debug("graphql -> HTTP %s: %s", status, scrub_text(text)[:300])
            self._raise_graphql(status, text)


    async def check_hosts(self) -> dict[str, str]:
        """Credential-free sanity check of the two hosts in the profile."""
        results: dict[str, str] = {}
        try:
            status, text, _ = await self._send(
                "GET", self._profile.discovery_url, "discovery", ("auth_base_url", "realm")
            )
            ok = status == 200 and "authorization_endpoint" in text
            results["auth"] = (
                "OK: login host and realm answer as an OpenID provider" if ok
                else f"HTTP {status}: host reachable, but realm not confirmed (check realm)"
            )
        except ToyotaError as err:
            results["auth"] = f"FAIL: {err.detail}"
        try:
            status, _, _ = await self._send(
                "GET",
                f"{self._profile.api_base_url}{self._profile.endpoint('vehicles')}",
                "gateway", ("api_base_url",),
            )
            results["api"] = f"OK: API host answers (HTTP {status} without credentials, as expected)"
        except ToyotaError as err:
            results["api"] = f"FAIL: {err.detail}"
        return results


def _graphql_unauthorised(payload: dict[str, Any]) -> bool:
    """AppSync often answers HTTP 200 with an errors list when the token is stale."""
    try:
        text = json.dumps(payload.get("errors", ""))
    except (TypeError, ValueError):
        return False
    return bool(re.search(r"unauthori[sz]ed|expired|not authenticated", text, re.I))
