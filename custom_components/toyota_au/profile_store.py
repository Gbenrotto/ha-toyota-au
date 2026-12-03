"""Where the region profile comes from.

Order: <config>/toyota_au_profile.json, then a profile bundled with the
integration (none ships yet), then whatever was stored on the config entry.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from homeassistant.core import HomeAssistant

from .api import Profile, ProfileError
from .const import PROFILE_FILENAME

_BUNDLED = Path(__file__).parent / "profiles" / "au.json"


def _read(path: Path) -> dict[str, Any] | None:
    if not path.is_file():
        return None
    try:
        raw = json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError) as err:
        raise ProfileError(f"{path.name} is not valid JSON ({err})") from err
    Profile.from_dict(raw)
    return {k: v for k, v in raw.items() if not str(k).startswith("_")}


async def async_load_profile(hass: HomeAssistant) -> tuple[dict[str, Any] | None, str]:
    """Return (profile dict or None, human-readable source).

    Raises ProfileError if a file exists but is invalid.
    """
    user_path = Path(hass.config.path(PROFILE_FILENAME))
    if (profile := await hass.async_add_executor_job(_read, user_path)) is not None:
        return profile, str(user_path)
    if (profile := await hass.async_add_executor_job(_read, _BUNDLED)) is not None:
        return profile, "built-in Australia profile"
    return None, ""
