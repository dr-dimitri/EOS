"""Home Assistant location and entity metadata for the guided setup."""

import math
import os
import re
from typing import Any, Literal

import requests

from akkudoktoreos.adapter.homeassistant import CORE_API, HOMEASSISTANT_ENTITY_ID_PREFIX

_CONFIG_DOMAINS = {
    "binary_sensor",
    "counter",
    "input_boolean",
    "input_number",
    "input_select",
    "input_text",
    "number",
    "select",
    "sensor",
    "switch",
    "text",
}


class HomeAssistantUnavailable(Exception):
    """The Supervisor could not supply usable data to the setup assistant."""


def _core_data(endpoint: Literal["config", "states"]) -> Any:
    """Read from the add-on's fixed Core API without exposing its token."""
    token = os.environ.get("SUPERVISOR_TOKEN")
    if not token:
        raise HomeAssistantUnavailable("Home Assistant is unavailable")
    try:
        response = requests.get(
            f"{CORE_API}/{endpoint}",
            headers={"Authorization": f"Bearer {token}"},
            timeout=5,
            allow_redirects=False,
        )
        if response.status_code != 200:
            raise HomeAssistantUnavailable("Home Assistant is unavailable")
        return response.json()
    except (requests.RequestException, ValueError) as error:
        raise HomeAssistantUnavailable("Home Assistant is unavailable") from error


def home_coordinates() -> dict[str, float]:
    """Return the configured Home Assistant latitude and longitude in degrees.

    Raises:
        HomeAssistantUnavailable: If the Supervisor or either coordinate is unavailable.
    """
    config = _core_data("config")
    if not isinstance(config, dict):
        raise HomeAssistantUnavailable("Invalid Home Assistant coordinates")
    coordinates: dict[str, float] = {}
    for key, limit in (("latitude", 90), ("longitude", 180)):
        value = config.get(key)
        if (
            isinstance(value, bool)
            or not isinstance(value, (int, float))
            or not -limit <= value <= limit
        ):
            raise HomeAssistantUnavailable("Invalid Home Assistant coordinates")
        coordinates[key] = float(value)
    return coordinates


def _entity_kind(entity_id: str, name: str, attributes: dict, state: object) -> str:
    """Classify a scalar by the units EOS actually consumes from the raw state."""
    unit = attributes.get("unit_of_measurement")
    device_class = attributes.get("device_class")
    if (
        entity_id.startswith("sensor.")
        and unit == "kWh"
        and device_class in (None, "energy")
        and attributes.get("state_class") == "total_increasing"
    ):
        return "energy"
    if unit == "W" and device_class in (None, "power"):
        return "power"
    if unit in ("°C", "° C") and device_class in (None, "temperature"):
        return "temperature"
    # A battery percentage is not a factor. Only suggest an explicitly
    # dimensionless SoC source for this measurement, even when it currently reads 0.
    words = set(re.findall(r"[^\W_]+", f"{entity_id} {name}".casefold()))
    if (
        unit in (None, "", "1")
        and ("soc" in words or "ladezustand" in words or {"state", "charge"} <= words)
        and words.intersection({"factor", "faktor", "ratio", "fraction"})
    ):
        return "soc"
    if entity_id.partition(".")[0] in {"number", "input_number", "counter"} or unit:
        return "number"
    try:
        if isinstance(state, str) and math.isfinite(float(state)):
            return "number"
    except ValueError:
        pass
    return "state"


def setup_entities() -> list[dict[str, str]]:
    """Return searchable entity descriptions for input fields, or an empty list offline.

    Only identifier, display name and measurement kind leave the server. Current
    state values and arbitrary Home Assistant attributes stay on the server.
    """
    try:
        states = _core_data("states")
    except HomeAssistantUnavailable:
        return []
    if not isinstance(states, list):
        return []
    entities = []
    for entry in states:
        if not isinstance(entry, dict):
            continue
        entity_id = entry.get("entity_id")
        if not isinstance(entity_id, str) or entity_id.startswith(HOMEASSISTANT_ENTITY_ID_PREFIX):
            continue
        domain, _, identifier = entity_id.partition(".")
        if not identifier or domain not in _CONFIG_DOMAINS:
            continue
        attributes = entry.get("attributes")
        if not isinstance(attributes, dict):
            attributes = {}
        name = attributes.get("friendly_name")
        if not isinstance(name, str) or not name.strip():
            name = entity_id
        entities.append(
            {
                "id": entity_id,
                "name": name,
                "kind": _entity_kind(entity_id, name, attributes, entry.get("state")),
            }
        )
    return sorted(entities, key=lambda entity: (entity["name"].casefold(), entity["id"]))
