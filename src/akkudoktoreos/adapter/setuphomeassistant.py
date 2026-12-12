"""Home Assistant location, entity metadata, and suggestions for the guided setup."""

import json
import logging
import math
import os
import re
import socket
import time
import unicodedata
from collections import Counter, defaultdict
from typing import Any, Literal, TypeGuard

import requests
from typing_extensions import TypedDict
from websockets.exceptions import WebSocketException
from websockets.sync.client import ClientConnection, connect

from akkudoktoreos.adapter.homeassistant import CORE_API, HOMEASSISTANT_ENTITY_ID_PREFIX

_CORE_WEBSOCKET = "ws://supervisor/core/websocket"
_ENERGY_PREFERENCES = "energy/get_prefs"
_DEVICE_REGISTRY = "config/device_registry/list"
_ENTITY_REGISTRY = "config/entity_registry/list"
_REGISTRY_REQUESTS = (_ENERGY_PREFERENCES, _DEVICE_REGISTRY, _ENTITY_REGISTRY)
# The WebSocket client logs frame contents at DEBUG, including its authentication message.
_WEBSOCKET_LOGGER = logging.getLogger(f"{__name__}.websocket")
_WEBSOCKET_LOGGER.setLevel(logging.WARNING)

_METER_STATISTICS = {
    "grid": {"grid_import": "stat_energy_from", "grid_export": "stat_energy_to"},
    "solar": {"pv_production": "stat_energy_from"},
    "home": {"load": "stat_energy_to"},
}
_LEGACY_GRID_FLOWS = {"grid_import": "flow_from", "grid_export": "flow_to"}
_DEVICE_MEASUREMENT_KINDS = {"soc", "temperature"}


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


class SetupDevice(TypedDict):
    """Registered Home Assistant device with its usable measurement entities."""

    name: str
    entities: list[SetupEntity]


class DiscoveredSetupDevice(TypedDict):
    """Device identity and measurement metadata available to guided setup."""

    id: str
    name: str
    manufacturer: str | None
    model: str | None
    source: Literal["homeassistant", "network"]
    host: str | None
    entities: list[SetupEntity]


class HomeAssistantSetupSuggestions(TypedDict):
    """Read-only suggestions collected from Home Assistant for the guided setup."""

    available: bool
    coordinates: dict[str, float] | None
    meters: dict[str, list[str]]
    devices: list[SetupDevice]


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


def _websocket_message(connection: ClientConnection, deadline: float) -> dict[str, Any]:
    """Read one JSON message within the overall Supervisor request deadline."""
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        raise TimeoutError("Home Assistant setup request timed out")
    message = json.loads(connection.recv(timeout=remaining))
    if not isinstance(message, dict):
        raise ValueError("Invalid Home Assistant WebSocket message")
    return message


def _core_setup_metadata(commands: tuple[str, ...] = _REGISTRY_REQUESTS) -> dict[str, Any]:
    """Read preferences and registries over one fixed, local WebSocket connection."""
    metadata: dict[str, Any] = {}
    token = os.environ.get("SUPERVISOR_TOKEN")
    if not token:
        return metadata

    try:
        # A pre-connected local socket prevents WebSocket redirects to another endpoint.
        with (
            socket.create_connection(("supervisor", 80), timeout=3) as sock,
            connect(
                _CORE_WEBSOCKET,
                sock=sock,
                proxy=None,
                open_timeout=3,
                close_timeout=1,
                max_size=32 * 1024 * 1024,
                logger=_WEBSOCKET_LOGGER,
                legacy=True,
            ) as connection,
        ):
            deadline = time.monotonic() + 5
            if _websocket_message(connection, deadline).get("type") != "auth_required":
                return metadata
            connection.send(json.dumps({"type": "auth", "access_token": token}))
            if _websocket_message(connection, deadline).get("type") != "auth_ok":
                return metadata

            pending = dict(enumerate(commands, start=1))
            for request_id, command in pending.items():
                connection.send(json.dumps({"id": request_id, "type": command}))
            while pending:
                message = _websocket_message(connection, deadline)
                response_id = message.get("id")
                if message.get("type") != "result" or type(response_id) is not int:
                    continue
                completed = pending.pop(response_id, None)
                if completed is not None and message.get("success") is True:
                    metadata[completed] = message.get("result")
    except (OSError, ValueError, WebSocketException):
        # Keep successful replies when a later request fails or the socket times out.
        pass
    return metadata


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


def _numeric_state(state: object) -> float | None:
    """Read a finite numeric state from the Home Assistant state payload."""
    if isinstance(state, str):
        try:
            if math.isfinite(value := float(state)):
                return value
        except ValueError:
            pass
    return None


def _entity_kind(entity_id: str, name: str, attributes: dict, state: object) -> str:
    """Classify a scalar by the units EOS actually consumes from the raw state."""
    domain = entity_id.partition(".")[0]
    if domain in {"binary_sensor", "input_boolean", "switch"}:
        return "boolean"
    unit = attributes.get("unit_of_measurement")
    device_class = attributes.get("device_class")
    value = _numeric_state(state)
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


def is_source_entity_id(entity_id: str) -> bool:
    """Check that an entity ID has a domain and identifier and is not an EOS output."""
    domain, _, identifier = entity_id.partition(".")
    return bool(domain and identifier and not entity_id.startswith(HOMEASSISTANT_ENTITY_ID_PREFIX))


def normalize_setup_device_name(name: str) -> str:
    """Match names to generated IDs even when accents or punctuation have been removed."""
    folded = unicodedata.normalize("NFKD", name).casefold()
    return "".join(character for character in folded if character.isalnum())


def _objects(value: object) -> list[dict[str, Any]]:
    """Keep the JSON objects from an optional array returned by Home Assistant."""
    return [entry for entry in value if isinstance(entry, dict)] if isinstance(value, list) else []


def _describe_entity(entry: dict[str, Any], fallback_name: str | None = None) -> SetupEntity | None:
    """Extract public entity metadata from one Home Assistant state entry."""
    entity_id = entry.get("entity_id")
    if not isinstance(entity_id, str) or not is_source_entity_id(entity_id):
        return None
    attributes = entry.get("attributes")
    if not isinstance(attributes, dict):
        attributes = {}
    name = attributes.get("friendly_name")
    if not isinstance(name, str) or not name.strip():
        name = fallback_name or entity_id
    return {
        "id": entity_id,
        "name": name,
        "kind": _entity_kind(entity_id, name, attributes, entry.get("state")),
    }


def setup_entities() -> list[SetupEntity]:
    """Return searchable entity descriptions for input fields, or an empty list offline.

    Only identifier, display name and measurement kind leave the server. Current
    state values and arbitrary Home Assistant attributes stay on the server.
    """
    try:
        states = _core_data("states")
    except HomeAssistantUnavailable:
        return []
    entities = [
        entity for entry in _objects(states) if (entity := _describe_entity(entry)) is not None
    ]
    return sorted(entities, key=lambda entity: (entity["name"].casefold(), entity["id"]))


def _meter_suggestions(preferences: object, eligible: set[str]) -> dict[str, list[str]]:
    """Match validated live energy entities to their role in the Energy dashboard."""
    if not isinstance(preferences, dict):
        return {}
    meters: defaultdict[str, set[str]] = defaultdict(set)
    for source in _objects(preferences.get("energy_sources")):
        source_type = source.get("type")
        if not isinstance(source_type, str):
            continue
        for role, statistic in _METER_STATISTICS.get(source_type, {}).items():
            if statistic in source:
                identifiers = [source[statistic]]
            elif (legacy_flow := _LEGACY_GRID_FLOWS.get(role)) is not None:
                identifiers = [entry.get(statistic) for entry in _objects(source.get(legacy_flow))]
            else:
                continue
            meters[role].update(
                entity_id
                for entity_id in identifiers
                if isinstance(entity_id, str) and entity_id in eligible
            )

    occurrences = Counter(entity_id for ids in meters.values() for entity_id in ids)
    return {
        role: unique
        for role, ids in meters.items()
        if (unique := sorted(entity_id for entity_id in ids if occurrences[entity_id] == 1))
    }


def _device_assignments(registry: object, entities: dict[str, SetupEntity]) -> dict[str, str]:
    """Associate visible, unambiguous entity IDs with their registry device IDs."""
    assignments: defaultdict[str, set[str]] = defaultdict(set)
    for entry in _objects(registry):
        entity_id = entry.get("entity_id")
        device_id = entry.get("device_id")
        if (
            isinstance(entity_id, str)
            and entity_id in entities
            and isinstance(device_id, str)
            and not entry.get("disabled_by")
            and not entry.get("hidden_by")
        ):
            assignments[entity_id].add(device_id)
    return {
        entity_id: next(iter(device_ids))
        for entity_id, device_ids in sorted(assignments.items())
        if len(device_ids) == 1
    }


def _device_suggestions(
    devices: object, registry: object, entities: dict[str, SetupEntity]
) -> list[SetupDevice]:
    """Group available measurement sensors by their registered Home Assistant device."""
    by_device: dict[str, SetupDevice] = {}
    for device in _objects(devices):
        device_id = device.get("id")
        name = device.get("name_by_user") or device.get("name")
        if (
            isinstance(device_id, str)
            and isinstance(name, str)
            and name.strip()
            and not device.get("disabled_by")
        ):
            by_device[device_id] = {"name": name.strip(), "entities": []}

    for entity_id, device_id in _device_assignments(registry, entities).items():
        if (registered := by_device.get(device_id)) is not None:
            registered["entities"].append(entities[entity_id])
    # Keep same-name devices even if their sensors are offline. Otherwise a matching EOS
    # device would appear to have a single plausible source when the name is ambiguous.
    eligible_names = {
        normalize_setup_device_name(device["name"])
        for device in by_device.values()
        if device["entities"]
    }
    return [
        device
        for device in by_device.values()
        if normalize_setup_device_name(device["name"]) in eligible_names
    ]


def _registry_text(value: object) -> str | None:
    """Return a nonempty string from a registry field."""
    return value.strip() if isinstance(value, str) and value.strip() else None


def _registered_sensors(registry: object) -> dict[str, SetupEntity]:
    """Describe visible, enabled sensor entries before reading live state metadata."""
    entities: dict[str, SetupEntity] = {}
    for entry in _objects(registry):
        entity_id = entry.get("entity_id")
        if (
            not isinstance(entity_id, str)
            or not is_source_entity_id(entity_id)
            or entry.get("disabled_by")
            or entry.get("hidden_by")
        ):
            continue
        domain = entity_id.partition(".")[0]
        if domain not in ("sensor", "binary_sensor"):
            continue
        entities[entity_id] = {
            "id": entity_id,
            "name": _registry_text(entry.get("name"))
            or _registry_text(entry.get("original_name"))
            or entity_id,
            "kind": "boolean" if domain == "binary_sensor" else "state",
        }
    return entities


def discover_setup_homeassistant_devices() -> list[DiscoveredSetupDevice]:
    """Read enabled Home Assistant devices with visible registered sensors.

    Returns:
        Devices and sensor descriptions sorted by device name, including sensors offline.
    """
    metadata = _core_setup_metadata((_DEVICE_REGISTRY, _ENTITY_REGISTRY))
    by_device: dict[str, DiscoveredSetupDevice] = {}
    for entry in _objects(metadata.get(_DEVICE_REGISTRY)):
        device_id = entry.get("id")
        if not isinstance(device_id, str) or not device_id.strip() or entry.get("disabled_by"):
            continue
        manufacturer = _registry_text(entry.get("manufacturer"))
        model = _registry_text(entry.get("model"))
        name = _registry_text(entry.get("name_by_user")) or _registry_text(entry.get("name"))
        by_device[device_id] = {
            "id": f"homeassistant:{device_id}",
            "name": name or model or manufacturer or device_id,
            "manufacturer": manufacturer,
            "model": model,
            "source": "homeassistant",
            "host": None,
            "entities": [],
        }

    registry = metadata.get(_ENTITY_REGISTRY)
    entities = _registered_sensors(registry)
    assignments = {
        entity_id: device_id
        for entity_id, device_id in _device_assignments(registry, entities).items()
        if device_id in by_device
    }
    if not assignments:
        return []

    try:
        states = _core_data("states")
    except HomeAssistantUnavailable:
        states = None
    for entry in _objects(states):
        entity_id = entry.get("entity_id")
        if isinstance(entity_id, str) and entity_id in assignments:
            entity = _describe_entity(entry, fallback_name=entities[entity_id]["name"])
            if entity is not None:
                state = entry.get("state")
                if (
                    entity_id.startswith("sensor.")
                    and state not in ("unknown", "unavailable")
                    and _numeric_state(state) is None
                ):
                    entity["kind"] = "state"
                entities[entity_id] = entity

    for entity_id, device_id in assignments.items():
        by_device[device_id]["entities"].append(entities[entity_id])
    return sorted(
        (device for device in by_device.values() if device["entities"]),
        key=lambda device: (device["name"].casefold(), device["id"]),
    )


def setup_suggestions() -> HomeAssistantSetupSuggestions:
    """Gather available coordinates, meter roles and device measurements without applying them."""
    try:
        coordinates = home_coordinates()
    except HomeAssistantUnavailable:
        coordinates = None
    try:
        states = _core_data("states")
    except HomeAssistantUnavailable:
        states = None

    meters: set[str] = set()
    device_entities: dict[str, SetupEntity] = {}
    for entry in _objects(states):
        value = _numeric_state(entry.get("state"))
        if value is None or (entity := _describe_entity(entry)) is None:
            continue
        if entity["kind"] == "energy" and value >= 0:
            meters.add(entity["id"])
        if entity["kind"] in _DEVICE_MEASUREMENT_KINDS:
            device_entities[entity["id"]] = entity

    metadata = _core_setup_metadata() if meters or device_entities else {}
    return {
        "available": coordinates is not None or isinstance(states, list),
        "coordinates": coordinates,
        "meters": _meter_suggestions(metadata.get(_ENERGY_PREFERENCES), meters),
        "devices": _device_suggestions(
            metadata.get(_DEVICE_REGISTRY), metadata.get(_ENTITY_REGISTRY), device_entities
        ),
    }
