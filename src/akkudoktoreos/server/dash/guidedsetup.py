"""Read and edit the configuration exposed by each guided setup step."""

from collections import Counter, defaultdict
from collections.abc import Iterator
from typing import Any, Literal, get_args, get_origin

import requests
from pydantic import BaseModel, TypeAdapter
from typing_extensions import TypedDict

from akkudoktoreos.adapter.setuphomeassistant import (
    HomeAssistantSetupInfo,
    HomeAssistantSetupSuggestions,
    SetupDevice,
    is_source_entity_id,
    normalize_setup_device_name,
)
from akkudoktoreos.config.config import ConfigEOS, GeneralSettings
from akkudoktoreos.config.configabc import ConfigSaveMode
from akkudoktoreos.devices.settings.batterysettings import BATTERY_DEFAULT_PROFILE
from akkudoktoreos.devices.settings.homeappliancesettings import (
    HomeApplianceCommonSettings,
)
from akkudoktoreos.devices.settings.invertersettings import INVERTER_DEFAULT_PROFILE
from akkudoktoreos.prediction.elecpriceenergycharts import EnergyChartsBiddingZones
from akkudoktoreos.server.dash.configuration import (
    create_config_details,
    get_nested_value,
)
from akkudoktoreos.server.dash.uihints import UI_HINTS
from akkudoktoreos.server.dash.wizard import (
    WIZARD_STEPS,
    WizardStep,
    config_value,
    step_config_names,
    step_todo,
    wizard_step,
)
from akkudoktoreos.server.rest.secrets import is_masked, is_secret_key
from akkudoktoreos.server.rest.setupdiscovery import SetupDeviceCandidate

_HOME_ASSISTANT_INFO = TypeAdapter(HomeAssistantSetupInfo)
_HOME_ASSISTANT_SUGGESTIONS = TypeAdapter(HomeAssistantSetupSuggestions)
_DEVICE_CANDIDATES = TypeAdapter(list[SetupDeviceCandidate])
_DEVICE_MAPPING = TypeAdapter(dict[str, str] | None)
_DEVICE_MAPPING_FIELD = "device_measurement_entity_ids"
_METER_FIELDS = {
    "grid_import": "grid_import_emr_entity_ids",
    "grid_export": "grid_export_emr_entity_ids",
    "pv_production": "pv_production_emr_entity_ids",
    "load": "load_emr_entity_ids",
}
_COORDINATE_LIMITS = {"latitude": 90, "longitude": 180}

# Only these settings may be repeated on the final review screen. Detailed
# configuration, especially connection settings, stays on its own step.
_REVIEW_VALUES = {
    "general.latitude",
    "general.longitude",
    "prediction.hours",
    "optimization.horizon_hours",
    "ems.mode",
    "pvforecast.provider",
    "weather.provider",
    "elecprice.provider",
    "elecfee.provider",
    "feedintariff.provider",
    "load.provider",
    "load.loadakkudoktor.loadakkudoktor_year_energy_kwh",
    "adapter.provider",
    "optimization.measurement_max_age_seconds",
}
_REVIEW_COUNTS = {
    "devices.batteries",
    "devices.inverters",
    "devices.electric_vehicles",
    "devices.home_appliances",
    "pvforecast.planes",
    "measurement.load_emr_keys",
    "adapter.homeassistant.device_measurement_entity_ids",
    "adapter.homeassistant.device_instruction_entity_ids",
    "adapter.homeassistant.config_entity_ids",
    "adapter.homeassistant.solution_entity_ids",
    *(f"adapter.homeassistant.{field}" for field in _METER_FIELDS.values()),
}
_DEVICE_GROUPS = ("batteries", "electric_vehicles", "inverters", "home_appliances")
_MEASUREMENT_PROPERTIES = {
    "measurement_key_soc_factor": "soc",
    "measurement_key_temperature_degc": "temperature",
    "measurement_key_charge_power_w": "power",
    "measurement_key_discharge_power_w": "power",
    "measurement_key_power_l1_w": "power",
    "measurement_key_power_l2_w": "power",
    "measurement_key_power_l3_w": "power",
    "measurement_key_power_3_phase_sym_w": "power",
    "measurement_key_full_charge_completed": "counter",
}


class SetupError(Exception):
    """A setup failure with a translatable code safe to send to the browser."""

    def __init__(self, code: str, status_code: int) -> None:
        """Associate the translated error code with its HTTP response status."""
        super().__init__(code)
        self.code = code
        self.status_code = status_code


class SetupSuggestion(TypedDict):
    """An editable proposal bound to a known guided setup field."""

    step: Literal["location", "measurements", "homeassistant"]
    key: str
    value: float | list[str] | dict[str, str]
    expectedValue: float | list[str] | dict[str, str] | None


class SetupSuggestions(TypedDict):
    """The proposals and Home Assistant availability for the start page."""

    available: bool
    suggestions: list[SetupSuggestion]


class SetupMeasurementTarget(TypedDict):
    """A free measurement on a configured EOS device."""

    deviceId: str
    key: str
    kind: str


class SetupDeviceInventory(TypedDict):
    """Discovered devices and available EOS measurement targets."""

    devices: list[SetupDeviceCandidate]
    targets: list[str]
    measurementTargets: list[SetupMeasurementTarget]


def _request(
    method: Literal["GET", "PUT"], url: str, *, value: Any = None, saving: bool = False
) -> dict[str, Any]:
    """Request a configuration snapshot without exposing server details or credentials."""
    try:
        response = requests.request(method, url, json=value, timeout=10)
        if method == "PUT" and 400 <= response.status_code < 500 and not saving:
            raise SetupError("invalid", 422)
        response.raise_for_status()
        config = response.json()
        if not isinstance(config, dict) or not isinstance(config.get("general"), dict):
            raise SetupError("unavailable", 502)
        return config
    except (requests.RequestException, ValueError) as error:
        raise SetupError("save_failed" if saving else "unavailable", 502) from error


def _config_target_types(config: dict[str, Any], saved: dict[str, str]) -> dict[str, str]:
    """Describe writable scalar fields of configured models, without exposing their values."""
    scalar_types = {bool: "boolean", int: "integer", float: "number", str: "text"}
    targets: dict[str, str] = {}
    saved_entries: dict[str, set[str]] = {}
    for path in saved:
        parts = path.strip("/").split("/")
        for i, key in enumerate(parts):
            saved_entries.setdefault("/".join(parts[:i]), set()).add(key)

    def visit(annotation: Any, value: Any, path: str) -> None:
        args = get_args(annotation)
        if len(args) == 2 and type(None) in args:
            annotation = next(arg for arg in args if arg is not type(None))
        if isinstance(annotation, type) and issubclass(annotation, BaseModel):
            if not isinstance(value, dict) or annotation.model_config.get("frozen"):
                return
            for name, field in annotation.model_fields.items():
                if name in value and not (field.frozen or field.exclude or is_secret_key(name)):
                    visit(field.annotation, value[name], f"{path}/{name}" if path else name)
        elif isinstance(annotation, type) and annotation in scalar_types:
            targets[path] = scalar_types[annotation]
        elif get_origin(annotation) in (dict, list) and get_args(annotation):
            entry_type = get_args(annotation)[-1]
            model_entries = isinstance(entry_type, type) and issubclass(entry_type, BaseModel)
            # Only model collections have declared fields to discover. For scalar
            # collections, inspect just the entries the user has already mapped.
            if get_origin(annotation) is dict and isinstance(value, dict):
                keys = value.keys() if model_entries else saved_entries.get(path, set())
                for key in keys:
                    if key and "/" not in key and not is_secret_key(key) and key in value:
                        visit(entry_type, value[key], f"{path}/{key}")
            elif get_origin(annotation) is list and isinstance(value, list):
                indices = saved_entries.get(path, set())
                if model_entries:
                    indices = indices.union(str(i) for i in range(len(value)))
                for index in indices:
                    try:
                        entry = value[int(index)]
                    except (IndexError, ValueError):
                        continue
                    visit(entry_type, entry, f"{path}/{index}")

    visit(ConfigEOS, config, "")
    for path in saved:
        normalized = path.strip("/")
        if normalized != path and normalized in targets:
            targets[path] = targets[normalized]
    return targets


def _metadata_strings(value: object) -> list[str]:
    """Keep usable identifiers from a remote list of measurement keys or entity IDs."""
    if not isinstance(value, list):
        return []
    return [entry for entry in value if isinstance(entry, str) and entry]


def _load_meter_options(config: dict[str, Any]) -> list[str]:
    """Suggest cumulative kWh meters without repurposing grid or PV readings."""
    measurements = config["measurement"]
    home: dict[str, Any] = get_nested_value(config, ["adapter", "homeassistant"], {})
    if not isinstance(home, dict):
        home = {}
    channels = measurements.get("channels")
    excluded = {
        key
        for role, field in _METER_FIELDS.items()
        if role != "load"
        for key in (
            _metadata_strings(measurements.get(f"{role}_emr_keys"))
            + _metadata_strings(home.get(field))
        )
    }
    if isinstance(channels, dict):
        for key, channel in channels.items():
            if (
                not isinstance(channel, dict)
                or channel.get("quantity") != "cumulative_energy"
                or channel.get("unit") != "kWh"
            ):
                excluded.add(key)
    keys = _metadata_strings(measurements.get("keys"))
    keys.extend(_metadata_strings(home.get("load_emr_entity_ids")))
    return [key for key in keys if key not in excluded]


def _device_measurements(
    devices: dict[str, Any],
) -> Iterator[tuple[str, list[tuple[str, str]]]]:
    """Yield each configured device with its registered measurement keys and roles."""
    for group in _DEVICE_GROUPS:
        members = devices.get(group)
        if not isinstance(members, dict):
            continue
        for device_id, device in members.items():
            if not isinstance(device, dict):
                continue
            if group == "home_appliances":
                counters = (
                    device.get("cycles_completed_measurement_key")
                    or f"{device_id}.cycles_completed"
                )
                start = device.get("run_started_measurement_key") or f"{device_id}.run_started_at"
                pairs = [(counters, "counter"), (start, "epoch")]
            else:
                pairs = [(device.get(prop), kind) for prop, kind in _MEASUREMENT_PROPERTIES.items()]
            registered = set(_metadata_strings(device.get("measurement_keys")))
            yield (
                device_id,
                [(key, kind) for key, kind in pairs if isinstance(key, str) and key in registered],
            )


def _measurement_kinds(devices: dict[str, Any]) -> dict[str, str]:
    """Map each device's registered keys to their roles, omitting conflicting roles."""
    roles: dict[str, set[str]] = defaultdict(set)
    for _, measurements in _device_measurements(devices):
        for key, kind in measurements:
            roles[key].add(kind)
    return {key: next(iter(kinds)) for key, kinds in roles.items() if len(kinds) == 1}


def _suggest_device_measurements(
    devices: dict[str, Any], home_devices: list[SetupDevice], saved: dict[str, str]
) -> dict[str, str]:
    """Add unique sensor matches to registered, unmapped EOS measurements."""
    sources: dict[str, list[SetupDevice]] = defaultdict(list)
    for device in home_devices:
        sources[normalize_setup_device_name(device["name"])].append(device)

    targets = [
        (normalize_setup_device_name(device_id), keys)
        for device_id, keys in _device_measurements(devices)
    ]
    target_names = Counter(name for name, _ in targets)
    target_keys = Counter(key for _, keys in targets for key, _ in keys)
    existing_keys = {key.replace("-", "_") for key in saved}
    used_entities = set(saved.values())
    mappings = saved.copy()
    for name, keys in targets:
        matches = sources.get(name, [])
        if not name or target_names[name] != 1 or len(matches) != 1:
            continue
        entities_by_kind: dict[str, set[str]] = defaultdict(set)
        for entity in matches[0]["entities"]:
            if is_source_entity_id(entity["id"]):
                entities_by_kind[entity["kind"]].add(entity["id"])
        target_kinds = Counter(kind for _, kind in keys)
        for key, kind in keys:
            # A generic unit or state class cannot identify phases, flows or events.
            if kind not in {"soc", "temperature"}:
                continue
            if (
                target_keys[key] != 1
                or target_kinds[kind] != 1
                or key.replace("-", "_") in existing_keys
            ):
                continue
            entities = entities_by_kind[kind]
            if len(entities) == 1 and not entities & used_entities:
                entity_id = next(iter(entities))
                mappings[key] = entity_id
                used_entities.add(entity_id)
    return mappings


def _saved_device_mapping(config: dict[str, Any]) -> dict[str, str] | None:
    """Read the configured mapping, keeping a null value for conflict checks."""
    saved = get_nested_value(config, ["adapter", "homeassistant", _DEVICE_MAPPING_FIELD], ...)
    return _DEVICE_MAPPING.validate_python(saved, strict=True)


def _device_mapping_draft(
    saved: dict[str, str] | None, mappings: dict[str, str]
) -> SetupSuggestion:
    """Create an editable draft with the exact original setting value."""
    return {
        "step": "homeassistant",
        "key": f"adapter.homeassistant.{_DEVICE_MAPPING_FIELD}",
        "value": mappings,
        "expectedValue": saved,
    }


def _device_mapping_suggestion(
    config: dict[str, Any], home_devices: list[SetupDevice]
) -> SetupSuggestion | None:
    """Propose additional readings for a valid current mapping field."""
    devices = config.get("devices")
    if not isinstance(devices, dict):
        return None
    try:
        saved = _saved_device_mapping(config)
    except ValueError:
        return None
    original = saved or {}
    mappings = _suggest_device_measurements(devices, home_devices, original)
    return _device_mapping_draft(saved, mappings) if mappings != original else None


def _field(key: str, details: dict[str, dict], config: dict[str, Any]) -> dict[str, Any]:
    value = config_value(details, key)
    annotation = details[key]["type"]
    hint = UI_HINTS.get(key)
    widget: str = hint.form if hint else "text"
    if widget == "map" and key.startswith("adapter.homeassistant.") and value is not None:
        # A foreign EOS server may supply malformed rows. Preserve its usable
        # mappings and let the user edit them through the regular map control.
        value = (
            {
                path: entity
                for path, entity in value.items()
                if isinstance(path, str) and isinstance(entity, str)
            }
            if isinstance(value, dict)
            else {}
        )
    secret = is_secret_key(key.rsplit(".", 1)[-1])
    nullable = "Optional[" in annotation or "None" in annotation
    field: dict[str, Any] = {
        "key": key,
        "value": None if secret else value,
        "readonly": details[key]["read-only"] != "rw",
        "secret": secret,
        "nullable": nullable,
    }
    if secret:
        field["configured"] = bool(value)

    options = list(hint.options) if hint else []
    # Home Assistant inputs share one typed catalog on their step. Output
    # fields still use the dedicated EOS instruction and solution options.
    if (
        hint
        and hint.options_from
        and hint.options_from != "adapter.homeassistant.homeassistant_entity_ids"
    ):
        options = config_value(details, hint.options_from) or []
    elif key == "weather.provider":
        options = config_value(details, "weather.providers") or []
        widget = "select"
    elif key == "general.config_save_mode":
        options = list(ConfigSaveMode)
        widget = "select"
    elif key == "measurement.load_emr_keys":
        options = _load_meter_options(config)
        widget = "select_list"
    elif key in {"elecprice.energycharts.bidding_zone", "feedintariff.energycharts.bidding_zone"}:
        options = list(EnergyChartsBiddingZones)
        widget = "select"

    if widget in {"select", "select_list"}:
        kind = "select" if widget == "select" else "multiselect"
        # An existing selection can outlive a provider's advertised values.
        selected = value if isinstance(value, list) else [value]
        field["options"] = list(
            dict.fromkeys(str(v) for v in [*options, *selected] if v is not None)
        )
    elif "dict[" in annotation or "list[" in annotation:
        kind = "json"
        shape = "object" if "dict[" in annotation else "array"
        field.update(widget=widget if hint else "list", shape=shape)
        if hint and hint.param_from:
            field["keys"] = _metadata_strings(config_value(details, hint.param_from))
        if key == "adapter.homeassistant.device_measurement_entity_ids":
            field["measurementKinds"] = _measurement_kinds(config["devices"])
        if key == "adapter.homeassistant.config_entity_ids":
            field["targetTypes"] = _config_target_types(config, value or {})
        if options:
            field["options"] = options
    elif annotation in {
        "float",
        "<class 'int'>",
        "<class 'float'>",
        "Optional[int]",
        "Optional[float]",
    }:
        kind = "number"
    elif isinstance(value, bool) or annotation in {"<class 'bool'>", "Optional[bool]"}:
        kind = "boolean"
    else:
        kind = "text"
    field["kind"] = kind
    return field


def _review(details: dict[str, dict]) -> dict[str, list[dict[str, Any]]]:
    """Summarize visible settings and count collections without exposing their entries."""
    summary: dict[str, list[dict[str, Any]]] = {}
    for step in WIZARD_STEPS[1:-1]:
        entries = []
        for key in step_config_names(step, details):
            if key in _REVIEW_VALUES:
                entries.append({"key": key, "value": config_value(details, key)})
            elif key in _REVIEW_COUNTS:
                entries.append({"key": key, "count": len(config_value(details, key) or [])})
        summary[step.id] = entries
    return summary


def _home_assistant_info(eos_url: str, *, include_entities: bool) -> dict[str, Any]:
    """Ask the connected EOS server about its own Home Assistant installation."""
    try:
        response = requests.get(
            f"{eos_url}/v1/adapter/homeassistant/setup",
            params={"include_entities": include_entities},
            timeout=10,
        )
        if response.status_code == 404:
            return {"legacy": True}
        response.raise_for_status()
        return dict(_HOME_ASSISTANT_INFO.validate_python(response.json(), strict=True))
    except (requests.RequestException, ValueError):
        return {}


def _profile_names(eos_url: str, kind: Literal["battery", "inverter"]) -> list[str]:
    """Offer the connected server's profiles, keeping manual setup usable offline."""
    try:
        response = requests.get(f"{eos_url}/v1/profile/{kind}", timeout=2)
        response.raise_for_status()
        entries = response.json()
    except (requests.RequestException, ValueError):
        return []
    if not isinstance(entries, list):
        return []
    return _metadata_strings([item.get("name") for item in entries if isinstance(item, dict)])


def _snapshot(
    config: dict[str, Any], step: WizardStep, eos_url: str, *, include_metadata: bool = True
) -> dict[str, Any]:
    # create_config_details uses a display placeholder for absent fields. Never
    # offer that placeholder as an editable value after an incomplete response.
    missing = object()
    if any(
        get_nested_value(config, name.split("."), missing) is missing
        for item in WIZARD_STEPS
        for name in item.config_names
    ):
        raise SetupError("unavailable", 502)
    details = create_config_details(ConfigEOS, config)
    names = step_config_names(step, details)
    if any(get_nested_value(config, name.split("."), missing) is missing for name in names):
        raise SetupError("unavailable", 502)
    state: dict[str, Any] = {
        "step": step.id,
        "steps": [
            {"id": item.id, "pending": bool(step_todo(item, details))} for item in WIZARD_STEPS
        ],
        "fields": [_field(name, details, config) for name in names],
    }
    needs_entities = step.id == "homeassistant" or "pvforecast.homeassistant.entity_id" in names
    if include_metadata and (step.id in {"start", "location", "devices"} or needs_entities):
        info = _home_assistant_info(eos_url, include_entities=needs_entities)
        if step.id in {"start", "devices"} and "available" in info:
            state["homeAssistantAvailable"] = info["available"]
        if step.id == "location":
            state["canImportHomeLocation"] = info.get("available") is True
            state["timezone"] = config_value(details, "general.timezone")
        if needs_entities:
            entities = {entity["id"]: entity for entity in info.get("entities", [])}
            if info.get("available") or info.get("legacy"):
                # Older EOS servers can omit domains or lack the metadata endpoint entirely.
                ids = config_value(details, "adapter.homeassistant.homeassistant_entity_ids")
                for entity_id in _metadata_strings(ids):
                    if is_source_entity_id(entity_id):
                        entities.setdefault(
                            entity_id, {"id": entity_id, "name": entity_id, "kind": "state"}
                        )
            state["entities"] = list(entities.values())
    if step.id == "homeassistant":
        state["adapterEnabled"] = "HomeAssistant" in (
            config_value(details, "adapter.provider") or []
        )
    if step.id == "finish":
        state["summary"] = _review(details)
    if step.id == "devices":
        state["targets"] = _device_targets(config)
        state["measurementTargets"] = _configured_measurement_targets(config)
        if include_metadata:
            state["profiles"] = {
                "battery": _profile_names(eos_url, "battery"),
                "inverter": _profile_names(eos_url, "inverter"),
            }
            state["deviceDefaults"] = {
                "devices.batteries": {"battery_profile": BATTERY_DEFAULT_PROFILE},
                "devices.electric_vehicles": {"battery_profile": BATTERY_DEFAULT_PROFILE},
                "devices.inverters": {"inverter_profile": INVERTER_DEFAULT_PROFILE},
                "devices.home_appliances": {
                    name: HomeApplianceCommonSettings.model_fields[name].default
                    for name in ("consumption_wh", "duration_h")
                },
            }
    return state


def setup_state(eos_host: str, eos_port: str | int, step: str = "start") -> dict[str, Any]:
    """Return the active step, its fields and current completion indicators."""
    current = wizard_step(step)
    if current.id != step:
        raise SetupError("invalid", 400)
    eos_url = f"http://{eos_host}:{eos_port}"
    config = _request("GET", f"{eos_url}/v1/config")
    return _snapshot(config, current, eos_url)


def setup_suggestions(eos_host: str, eos_port: str | int) -> SetupSuggestions:
    """Prepare Home Assistant suggestions against the connected EOS configuration.

    Args:
        eos_host: Hostname of the connected EOS server.
        eos_port: Port of the EOS REST API.

    Returns:
        Guided setup proposals for fields that can be prefilled without replacing saved choices.

    Raises:
        SetupError: If the connected EOS server cannot return usable data.
    """
    eos_url = f"http://{eos_host}:{eos_port}"
    try:
        response = requests.get(f"{eos_url}/v1/adapter/homeassistant/setup/suggestions", timeout=30)
        if response.status_code == 404:
            return {"available": False, "suggestions": []}
        response.raise_for_status()
        home = _HOME_ASSISTANT_SUGGESTIONS.validate_python(response.json(), strict=True)
    except (requests.RequestException, ValueError) as error:
        raise SetupError("unavailable", 502) from error

    suggestions: list[SetupSuggestion] = []
    if not home["available"]:
        return {"available": False, "suggestions": suggestions}

    config = _request("GET", f"{eos_url}/v1/config")
    general = config["general"]
    coordinates = home["coordinates"]
    if coordinates is not None and all(
        name in coordinates
        and -limit <= coordinates[name] <= limit
        and name in general
        and general[name] in (None, GeneralSettings.model_fields[name].default, coordinates[name])
        for name, limit in _COORDINATE_LIMITS.items()
    ):
        for name in _COORDINATE_LIMITS:
            if general[name] != coordinates[name]:
                suggestions.append(
                    {
                        "step": "location",
                        "key": f"general.{name}",
                        "value": coordinates[name],
                        "expectedValue": general[name],
                    }
                )

    adapter = get_nested_value(config, ["adapter", "homeassistant"])
    if isinstance(adapter, dict):
        used_meters = {
            entity_id
            for field in _METER_FIELDS.values()
            for entity_id in _metadata_strings(adapter.get(field))
        }
        for role, field in _METER_FIELDS.items():
            if field not in adapter or adapter[field] not in (None, []):
                continue
            ids = list(
                dict.fromkeys(
                    entity_id
                    for entity_id in home["meters"].get(role, [])
                    if entity_id not in used_meters and is_source_entity_id(entity_id)
                )
            )
            if ids:
                suggestions.append(
                    {
                        "step": "homeassistant",
                        "key": f"adapter.homeassistant.{field}",
                        "value": ids,
                        "expectedValue": adapter[field],
                    }
                )

        if (mapping := _device_mapping_suggestion(config, home["devices"])) is not None:
            suggestions.append(mapping)

        adapters = config["adapter"]
        if (
            any(suggestion["step"] == "homeassistant" for suggestion in suggestions)
            and adapters.get("provider", ...) is None
            and "HomeAssistant" in _metadata_strings(adapters.get("providers"))
        ):
            suggestions.append(
                {
                    "step": "measurements",
                    "key": "adapter.provider",
                    "value": ["HomeAssistant"],
                    "expectedValue": None,
                }
            )

    return {"available": True, "suggestions": suggestions}


def _read_setup_devices(
    eos_url: str, *, host: str | None = None, include_network: bool = False
) -> list[SetupDeviceCandidate]:
    """Fetch and validate device discovery metadata from the connected EOS server."""
    url = f"{eos_url}/v1/adapter/setup/devices"
    try:
        if host is not None:
            response = requests.post(url, json={"host": host}, timeout=30)
        elif include_network:
            response = requests.post(url, json={"include_network": True}, timeout=30)
        else:
            response = requests.get(url, timeout=30)
        if host is not None and response.status_code == 422:
            raise SetupError("invalid_host", 422)
        response.raise_for_status()
        return _DEVICE_CANDIDATES.validate_python(response.json(), strict=True)
    except (requests.RequestException, ValueError) as error:
        raise SetupError("unavailable", 502) from error


def _device_targets(config: dict[str, Any]) -> list[str]:
    """List uniquely identified configured devices that accept supported readings."""
    devices = config.get("devices")
    if not isinstance(devices, dict):
        return []
    targets = list(_device_measurements(devices))
    names = Counter(normalize_setup_device_name(name) for name, _ in targets)
    return sorted(
        name
        for name, measurements in targets
        if names[normalize_setup_device_name(name)] == 1
        and any(kind in {"soc", "temperature"} for _, kind in measurements)
    )


def _free_measurement_targets(
    devices: object, saved: dict[str, str] | None
) -> list[SetupMeasurementTarget]:
    """List free registered targets with unique device IDs and measurement keys."""
    if not isinstance(devices, dict):
        return []
    measurements = sorted(_device_measurements(devices))
    device_ids = Counter(device_id for device_id, _ in measurements)
    keys = Counter(key.replace("-", "_") for _, rows in measurements for key, _ in rows)
    occupied = {key.replace("-", "_") for key in saved or {}}
    return [
        {"deviceId": device_id, "key": key, "kind": kind}
        for device_id, rows in measurements
        if device_ids[device_id] == 1
        for key, kind in sorted(rows)
        if keys[key.replace("-", "_")] == 1 and key.replace("-", "_") not in occupied
    ]


def _configured_measurement_targets(config: dict[str, Any]) -> list[SetupMeasurementTarget]:
    """Read the free targets from the same configuration as the current step."""
    try:
        saved = _saved_device_mapping(config)
    except ValueError:
        return []
    return _free_measurement_targets(config.get("devices"), saved)


def setup_devices(
    eos_host: str, eos_port: str | int, *, host: str | None = None, include_network: bool = False
) -> SetupDeviceInventory:
    """List discoveries and existing EOS targets for guided setup."""
    eos_url = f"http://{eos_host}:{eos_port}"
    devices = _read_setup_devices(eos_url, host=host, include_network=include_network)
    config = _request("GET", f"{eos_url}/v1/config")
    return {
        "devices": devices,
        "targets": _device_targets(config),
        "measurementTargets": _configured_measurement_targets(config),
    }


def _assign_selected_sensor(eos_url: str, data: dict[str, Any]) -> SetupSuggestions:
    """Draft exactly one explicit, compatible sensor assignment."""
    device_id = data.get("deviceId")
    entity_id = data.get("entityId")
    target_id = data.get("targetId")
    measurement_key = data.get("measurementKey")
    if (
        not isinstance(device_id, str)
        or not device_id.startswith("homeassistant:")
        or not isinstance(entity_id, str)
        or not entity_id.startswith("sensor.")
        or not is_source_entity_id(entity_id)
        or not isinstance(target_id, str)
        or not target_id
        or not isinstance(measurement_key, str)
        or not measurement_key
    ):
        raise SetupError("invalid", 400)
    config = _request("GET", f"{eos_url}/v1/config")
    try:
        saved = _saved_device_mapping(config)
    except ValueError as exc:
        raise SetupError("sensor_assignment_unavailable", 409) from exc
    target = next(
        (
            target
            for target in _free_measurement_targets(config.get("devices"), saved)
            if target["deviceId"] == target_id and target["key"] == measurement_key
        ),
        None,
    )
    if target is None:
        raise SetupError("sensor_assignment_unavailable", 409)
    source_kind = next(
        (
            entity["kind"]
            for device in _read_setup_devices(eos_url)
            if device["source"] == "homeassistant" and device["id"] == device_id
            for entity in device["entities"]
            if entity["id"] == entity_id
        ),
        None,
    )
    if source_kind == "positive_power":
        source_kind = "power"
    if source_kind != target["kind"]:
        raise SetupError("sensor_assignment_unavailable", 409)
    mappings = {**(saved or {}), measurement_key: entity_id}
    return {"available": True, "suggestions": [_device_mapping_draft(saved, mappings)]}


def _suggest_selected_device(eos_url: str, data: dict[str, Any]) -> SetupSuggestions:
    """Prepare a draft for an explicitly selected HA device and EOS target."""
    device_id = data.get("deviceId")
    target_id = data.get("targetId")
    if not isinstance(device_id, str) or not device_id.startswith("homeassistant:"):
        raise SetupError("invalid", 400)
    config = _request("GET", f"{eos_url}/v1/config")
    if not isinstance(target_id, str) or target_id not in _device_targets(config):
        raise SetupError("invalid", 400)
    selected = [
        device
        for device in _read_setup_devices(eos_url, include_network=False)
        if device["source"] == "homeassistant" and device["id"] == device_id
    ]
    if len(selected) != 1:
        return {"available": True, "suggestions": []}
    mapping = _device_mapping_suggestion(
        config, [{"name": target_id, "entities": selected[0]["entities"]}]
    )
    return {"available": True, "suggestions": [mapping] if mapping else []}


def _apply_coordinates(eos_url: str, data: dict[str, Any]) -> dict[str, Any]:
    """Apply a reviewed coordinate pair in one sparse update to the connected EOS."""
    coordinates = data.get("value")
    if (
        not isinstance(coordinates, dict)
        or coordinates.keys() != _COORDINATE_LIMITS.keys()
        or any(
            type(coordinates[name]) not in (int, float) or not -limit <= coordinates[name] <= limit
            for name, limit in _COORDINATE_LIMITS.items()
        )
    ):
        raise SetupError("invalid", 400)
    url = f"{eos_url}/v1/config"
    step = wizard_step("location")
    current = _snapshot(_request("GET", url), step, eos_url, include_metadata=False)
    editable = {
        field["key"]: field["value"] for field in current["fields"] if not field["readonly"]
    }
    if any(f"general.{name}" not in editable for name in coordinates):
        raise SetupError("invalid", 400)
    if data.get("expectedValue") != {name: editable[f"general.{name}"] for name in coordinates}:
        raise SetupError("suggestion_conflict", 409)
    config = _request("PUT", url, value={"general": coordinates})
    return _snapshot(config, step, eos_url)


def setup_action(eos_host: str, eos_port: str | int, data: dict[str, Any]) -> dict[str, Any]:
    """Apply a visible setting or save on the final step and return the resulting state.

    Args:
        eos_host: Hostname of the connected EOS server.
        eos_port: Port of the EOS REST API.
        data: Submitted step, action, field key and typed JSON value.

    Raises:
        SetupError: When the input is invalid or EOS cannot complete the request.
    """
    step = wizard_step(data.get("step"))
    if step.id != data.get("step"):
        raise SetupError("invalid", 400)
    eos_url = f"http://{eos_host}:{eos_port}"
    url = f"{eos_url}/v1/config"
    if data.get("action") == "assign_sensor" and step.id == "devices":
        return dict(_assign_selected_sensor(eos_url, data))
    if data.get("action") == "suggest_device" and step.id == "devices":
        return dict(_suggest_selected_device(eos_url, data))
    if data.get("action") == "apply_coordinates" and step.id == "location":
        return _apply_coordinates(eos_url, data)
    if data.get("action") == "import_home_location" and step.id == "location":
        try:
            config = _request("PUT", f"{eos_url}/v1/adapter/homeassistant/location")
        except SetupError as error:
            raise SetupError("location_unavailable", 502) from error
        return _snapshot(config, step, eos_url)
    if data.get("action") == "save" and step.id == "finish":
        return _snapshot(_request("PUT", f"{url}/file", saving=True), step, eos_url)
    key = data.get("key")
    if data.get("action") != "update" or not isinstance(key, str) or "value" not in data:
        raise SetupError("invalid", 400)
    state = _snapshot(_request("GET", url), step, eos_url, include_metadata=False)
    field = next((field for field in state["fields"] if field["key"] == key), None)
    if not field or field["readonly"]:
        raise SetupError("invalid", 400)
    if "expectedValue" in data and data["expectedValue"] != field["value"]:
        raise SetupError("suggestion_conflict", 409)
    value = data["value"]
    if field["secret"] and is_masked(key.rsplit(".", 1)[-1], value):
        return state
    config = _request("PUT", f"{url}/{key.replace('.', '/')}", value=value)
    return _snapshot(config, step, eos_url)
