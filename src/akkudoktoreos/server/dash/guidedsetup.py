"""Read and edit the configuration exposed by each guided setup step."""

from typing import Any, Literal, get_args, get_origin

import requests
from pydantic import BaseModel

from akkudoktoreos.config.config import ConfigEOS
from akkudoktoreos.config.configabc import ConfigSaveMode
from akkudoktoreos.prediction.elecpriceenergycharts import EnergyChartsBiddingZones
from akkudoktoreos.server.dash.configuration import create_config_details, get_nested_value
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


def _config_target_type(config: dict[str, Any], path: str) -> str | None:
    """Find the declared scalar type of an existing writable adapter target."""
    annotation: Any = ConfigEOS
    value: Any = config
    for key in path.strip("/").split("/"):
        if not key or is_secret_key(key):
            return None
        if isinstance(value, dict) and key in value:
            if isinstance(annotation, type) and issubclass(annotation, BaseModel):
                field = annotation.model_fields.get(key)
                if field is None or field.frozen or field.exclude:
                    return None
                annotation = field.annotation
            elif get_origin(annotation) is dict and len(get_args(annotation)) == 2:
                annotation = get_args(annotation)[1]
            else:
                return None
            value = value[key]
        elif isinstance(value, list) and get_origin(annotation) is list and get_args(annotation):
            try:
                value = value[int(key)]
            except (ValueError, IndexError):
                return None
            annotation = get_args(annotation)[0]
        else:
            return None
        args = get_args(annotation)
        if len(args) == 2 and type(None) in args:
            annotation = next(arg for arg in args if arg is not type(None))
    if isinstance(annotation, type):
        return {bool: "boolean", int: "integer", float: "number", str: "text"}.get(annotation)
    return None


def _measurement_kinds(devices: dict[str, Any]) -> dict[str, str]:
    """Map each device's registered keys to their roles, omitting conflicting roles."""
    roles: dict[str, set[str]] = {}
    for group in _DEVICE_GROUPS:
        for device_id, device in (devices.get(group) or {}).items():
            if group == "home_appliances":
                counters = (
                    device.get("cycles_completed_measurement_key")
                    or f"{device_id}.cycles_completed"
                )
                start = device.get("run_started_measurement_key") or f"{device_id}.run_started_at"
                pairs = [(counters, "counter"), (start, "epoch")]
            else:
                pairs = [(device.get(prop), kind) for prop, kind in _MEASUREMENT_PROPERTIES.items()]
            registered = set(device.get("measurement_keys") or [])
            for key, kind in pairs:
                if key in registered:
                    roles.setdefault(key, set()).add(kind)
    return {key: next(iter(kinds)) for key, kinds in roles.items() if len(kinds) == 1}


def _device_target_paths(devices: dict[str, Any]) -> set[str]:
    """Find energy, power and temperature settings of the configured devices."""
    paths: set[str] = set()
    for group in _DEVICE_GROUPS:
        for device_id, device in (devices.get(group) or {}).items():
            prefix = f"devices/{group}/{device_id}/"
            for parent, settings in (
                ("", device),
                ("profile_adjustment/", device.get("profile_adjustment") or {}),
            ):
                for name in settings:
                    if name.endswith(("_w", "_degc")) or name in {
                        "nominal_capacity_wh",
                        "consumption_wh",
                    }:
                        paths.add(prefix + parent + name)
    return paths


def _field(key: str, details: dict[str, dict], config: dict[str, Any]) -> dict[str, Any]:
    value = config_value(details, key)
    annotation = details[key]["type"]
    hint = UI_HINTS.get(key)
    widget: str = hint.form if hint else "text"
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
            field["keys"] = config_value(details, hint.param_from) or []
        if key == "adapter.homeassistant.device_measurement_entity_ids":
            field["measurementKinds"] = _measurement_kinds(config["devices"])
        if key == "adapter.homeassistant.config_entity_ids":
            paths = {name.replace(".", "/") for step in WIZARD_STEPS for name in step.config_names}
            paths.update(value or {})
            paths.update(_device_target_paths(config["devices"]))
            field["targetTypes"] = {
                path: scalar_type
                for path in sorted(paths)
                if (scalar_type := _config_target_type(config, path))
            }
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
        info = response.json()
        return info if isinstance(info, dict) else {}
    except (requests.RequestException, ValueError):
        return {}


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
    if include_metadata and step.id in {"location", "homeassistant"}:
        info = _home_assistant_info(eos_url, include_entities=step.id == "homeassistant")
        if step.id == "location":
            state["canImportHomeLocation"] = info.get("available") is True
        else:
            state["entities"] = info.get("entities", [])
            if info.get("legacy"):
                # Older EOS servers expose IDs without units or device classes.
                # Keep the original meter lookup available as an explicit ID search.
                ids = config_value(details, "adapter.homeassistant.homeassistant_entity_ids") or []
                state["legacySensorIds"] = [id_ for id_ in ids if id_.startswith("sensor.")]
    if step.id == "finish":
        state["summary"] = _review(details)
    return state


def setup_state(eos_host: str, eos_port: str | int, step: str = "start") -> dict[str, Any]:
    """Return the active step, its fields and current completion indicators."""
    current = wizard_step(step)
    if current.id != step:
        raise SetupError("invalid", 400)
    eos_url = f"http://{eos_host}:{eos_port}"
    config = _request("GET", f"{eos_url}/v1/config")
    return _snapshot(config, current, eos_url)


def setup_action(eos_host: str, eos_port: str | int, data: dict[str, Any]) -> dict[str, Any]:
    """Apply one visible field or save on the final step and return the resulting state.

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
    value = data["value"]
    if field["secret"] and is_masked(key.rsplit(".", 1)[-1], value):
        return state
    config = _request("PUT", f"{url}/{key.replace('.', '/')}", value=value)
    return _snapshot(config, step, eos_url)
