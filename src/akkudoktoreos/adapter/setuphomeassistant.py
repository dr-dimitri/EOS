"""Home Assistant location and entity metadata for the guided setup."""

import math
import os
import re
from typing import Any, Literal, TypeGuard

import requests
from typing_extensions import TypedDict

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


class SetupEntity(TypedDict):
    """Public description of a Home Assistant entity for an EOS input."""

    id: str
    name: str
    kind: str


class HomeAssistantSetupInfo(TypedDict):
    """Setup capabilities of the Home Assistant installation connected to EOS."""

    available: bool
    entities: list[SetupEntity]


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


def _integer_attribute(value: object) -> TypeGuard[int | float]:
    """Check that an HA number helper's numeric bound or step is an integer."""
    return type(value) is int or (isinstance(value, float) and value.is_integer())


def _entity_kind(entity_id: str, name: str, attributes: dict, state: object) -> str:
    """Classify a scalar by the units EOS actually consumes from the raw state."""
    domain = entity_id.partition(".")[0]
    if domain in {"binary_sensor", "input_boolean", "switch"}:
        return "boolean"
    if domain in {"input_select", "input_text", "select", "text"}:
        return "text"
    unit = attributes.get("unit_of_measurement")
    device_class = attributes.get("device_class")
    value = None
    try:
        if isinstance(state, str) and math.isfinite(parsed := float(state)):
            value = parsed
    except ValueError:
        pass
    unknown = state in (None, "unknown", "unavailable")
    if domain == "counter":
        if unknown or (value is not None and value >= 0 and value.is_integer()):
            return "counter"
        return "number"
    if (
        domain == "sensor"
        and unit == "kWh"
        and device_class in (None, "energy")
        and attributes.get("state_class") == "total_increasing"
    ):
        return "energy"
    if unit == "Wh" and device_class in (None, "energy", "energy_storage"):
        if value is not None and value > 0 and value.is_integer():
            return "positive_integer_wh"
        return "energy_wh"
    if unit == "W" and device_class in (None, "power"):
        return "positive_power" if value is not None and value > 0 else "power"
    if unit in ("°C", "° C") and device_class in (None, "temperature"):
        return "temperature"
    # A battery percentage is not a factor. Only suggest an explicitly
    # dimensionless SoC source for this measurement, even when it currently reads 0.
    words = set(re.findall(r"[^\W_]+", f"{entity_id} {name}".casefold()))
    if (
        unit in (None, "", "1")
        and (unknown or (value is not None and 0 <= value <= 1))
        and ("soc" in words or "ladezustand" in words or {"state", "charge"} <= words)
        and words.intersection({"factor", "faktor", "ratio", "fraction"})
    ):
        return "soc"
    if domain in {"sensor", "number", "input_number"} and value is not None:
        # HA timestamp sensors normally return ISO strings, whereas EOS reads
        # Unix seconds directly, including zero when the appliance is idle.
        if (
            device_class in (None, "timestamp")
            and unit in (None, "", "s")
            and 0 <= value < 253402300800  # start of year 10000 in Unix seconds
            and words.intersection({"unix", "epoch", "unixtime", "unixtimestamp", "unixzeit"})
            and not words.intersection(
                {"ms", "us", "ns", "milliseconds", "microseconds", "nanoseconds"}
            )
        ):
            return "epoch"
        if (
            device_class is None
            and value >= 0
            and value.is_integer()
            and (
                unit in ("cycles", "counts", "events", "Zyklen")
                or (
                    unit in (None, "", "1")
                    and (
                        words.intersection({"count", "counter", "anzahl", "zähler", "zaehler"})
                        or {"cycles", "completed"} <= words
                        or {"full", "charge", "completed"} <= words
                    )
                )
            )
        ):
            return "counter"
    if domain in {"number", "input_number"} and unit in (None, "", "1") and device_class is None:
        minimum = attributes.get("min")
        step = attributes.get("step")
        if (
            _integer_attribute(minimum)
            and _integer_attribute(step)
            and step > 0
            and (
                (unknown and minimum >= 0)
                or (value is not None and value >= 0 and value.is_integer())
            )
        ):
            return "integer"
    if domain in {"number", "input_number"} or unit or value is not None:
        return "number"
    return "state"


def setup_entities() -> list[SetupEntity]:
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
    entities: list[SetupEntity] = []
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
