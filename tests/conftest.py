"""Fixtures: a running fake Toyota backend and profiles pointed at it."""

from __future__ import annotations

from pathlib import Path as _Path

# Make custom_components importable as a package without shipping an __init__.py
# into the repo (one there would break every custom integration if the folder
# were ever copied wholesale into <config>/custom_components).
_shim = _Path(__file__).resolve().parents[1] / "custom_components" / "__init__.py"
if not _shim.exists():
    _shim.write_text("")


from dataclasses import replace

from aiohttp.test_utils import TestServer
import pytest

from custom_components.toyota_au import api

from .mock_toyota import FakeToyota


@pytest.fixture(autouse=True)
def _enable(enable_custom_integrations, socket_enabled):
    """Load the custom integration and allow the localhost mock server."""


@pytest.fixture
def fake_options() -> dict:
    return {}


@pytest.fixture
async def fake(fake_options, monkeypatch):
    """Start the fake backend and route every Profile to it.

    Profiles must be https://, so the URLs are swapped after validation.
    """
    backend = FakeToyota(**fake_options)
    server = TestServer(backend.app())
    await server.start_server()
    base = str(server.make_url("")).rstrip("/")

    original = api.Profile.from_dict.__func__

    def patched(cls, raw):
        return replace(
            original(cls, raw), auth_base_url=base, api_base_url=base, graphql_base_url=base
        )

    monkeypatch.setattr(api.Profile, "from_dict", classmethod(patched))
    backend.base = base
    yield backend
    await server.close()


@pytest.fixture
def all_entities_enabled(monkeypatch):
    """Create even entities that are disabled by default, for state assertions."""
    from homeassistant.helpers import entity

    monkeypatch.setattr(
        entity.Entity, "entity_registry_enabled_default", property(lambda self: True)
    )
