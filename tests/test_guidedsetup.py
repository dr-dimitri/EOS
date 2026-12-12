"""Tests for the data and editing interface of the guided setup."""

import json
from copy import deepcopy
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import Mock, call

import pytest
import requests
from fastapi import FastAPI
from fastapi.testclient import TestClient

from akkudoktoreos.adapter.setuphomeassistant import (
    DiscoveredSetupDevice,
    HomeAssistantSetupSuggestions,
)
from akkudoktoreos.config.config import ConfigEOS, GeneralSettings
from akkudoktoreos.devices.profile.batteryprofile import BatteryProfileSettings
from akkudoktoreos.server.dash import guidedsetup
from akkudoktoreos.server.dash.guidedsetup import (
    SetupError,
    setup_action,
    setup_state,
    setup_suggestions,
)
from akkudoktoreos.server.rest import setupdiscovery
from akkudoktoreos.server.rest.error import register_problem_handlers


@pytest.fixture
def config(config_eos: ConfigEOS) -> dict[str, Any]:
    """The configuration served by the REST API."""
    return json.loads(config_eos.model_dump_json())


@pytest.fixture
def api(monkeypatch: pytest.MonkeyPatch, config: dict[str, Any]) -> Mock:
    """Replace the EOS REST API with an in-memory response."""
    request = Mock(return_value=Mock(status_code=200, json=Mock(return_value=config)))
    monkeypatch.setattr(guidedsetup.requests, "request", request)
    monkeypatch.setattr(guidedsetup.requests, "get", Mock(return_value=Mock(json=lambda: {})))
    return request


class TestGuidedSetup:
    """Guided setup snapshots and authorized writes."""

    @pytest.mark.parametrize(
        ("rows", "expected"),
        [
            ([None], {}),
            (
                {"server/verbose": "input_boolean.debug", "invalid": []},
                {"server/verbose": "input_boolean.debug"},
            ),
        ],
    )
    def test_incomplete_remote_mapping_rows(
        self, api: Mock, config: dict[str, Any], rows: Any, expected: dict[str, str]
    ) -> None:
        """Read a foreign configuration without losing usable mappings or applying an edit."""
        config["adapter"]["homeassistant"]["config_entity_ids"] = rows
        state = setup_state("eos", 8503, "homeassistant")
        field = next(
            field for field in state["fields"] if field["key"].endswith(".config_entity_ids")
        )
        assert field["value"] == expected
        assert not field["readonly"]
        assert api.call_count == 1 and api.call_args.args[0] == "GET"

    def test_config_mapping_only_exposes_existing_scalar_types(
        self, config: dict[str, Any], api: Mock
    ) -> None:
        """Resolve new paths across device groups while excluding private and read-only data."""
        capacity = "devices/batteries/bat1/profile_adjustment/nominal_capacity_wh"
        config["devices"]["batteries"] = {
            "bat1": {"profile_adjustment": {"nominal_capacity_wh": None}}
        }
        config["devices"]["heat_sources"] = {"heater": {"max_electric_power_w": 2000}}
        mappings = config["adapter"]["homeassistant"]
        private_map = "adapter/homeassistant/device_measurement_entity_ids"
        mappings["device_measurement_entity_ids"] = {
            "stored": "sensor.manual",
            "another": "sensor.other",
            "api_key": "sensor.manual",
        }
        config["pvforecast"]["solcast"]["api_key"] = "private-api-key"
        paths = [
            "server/verbose",
            "general/timezone_override",
            "general/timezone",
            "pvforecast/solcast/api_key",
            "devices/batteries/missing/profile_adjustment/nominal_capacity_wh",
            "devices/batteries",
        ]
        mappings["config_entity_ids"] = dict.fromkeys(
            [*paths, f"{private_map}/stored", f"{private_map}/api_key"], "sensor.manual"
        )
        state = setup_state("eos", 8503, "homeassistant")
        field = next(
            field for field in state["fields"] if field["key"].endswith(".config_entity_ids")
        )
        assert field["kind"] == "json"
        types = field["targetTypes"]
        assert types[capacity] == "integer"
        assert types["devices/grid_connection/import_limit_w"] == "number"
        assert types["devices/heat_sources/heater/max_electric_power_w"] == "number"
        assert types[f"{private_map}/stored"] == "text"
        assert f"{private_map}/another" not in types
        assert f"{private_map}/api_key" not in types
        assert types["server/verbose"] == "boolean"
        assert types["general/timezone_override"] == "text"
        assert types["general/latitude"] == "number"
        assert all(path not in types for path in paths[2:])
        assert "private-api-key" not in json.dumps(state)

    def test_measurement_roles_follow_configured_devices(
        self, config: dict[str, Any], config_eos: ConfigEOS, api: Mock
    ) -> None:
        """Use the measurement's actual role even when its configured name is misleading."""
        config_eos.merge_settings_from_dict(
            {
                "devices": {
                    "batteries": {
                        "bat1": {
                            "full_charge_completion": "measurement",
                            "full_charge_completed_measurement_key": "custom-battery-events",
                            "profile_adjustment": {"nominal_capacity_wh": 3000},
                        }
                    },
                    "home_appliances": {
                        "washer": {
                            "cycles_completed_measurement_key": "washer-soc-factor",
                            "run_started_measurement_key": "washer-start",
                        },
                        "dryer": {},
                        "unknown": {
                            "cycles_completed_measurement_key": "shared-key",
                            "run_started_measurement_key": "shared-key",
                        },
                    },
                }
            }
        )
        config.update(config_eos.model_dump(mode="json"))
        state = setup_state("eos", 8503, "homeassistant")
        field = next(
            field
            for field in state["fields"]
            if field["key"].endswith(".device_measurement_entity_ids")
        )
        kinds = field["measurementKinds"]
        assert kinds["bat1-soc-factor"] == "soc"
        assert kinds["bat1-charge-power-w"] == "power"
        assert kinds["bat1-temperature-degc"] == "temperature"
        assert kinds["custom-battery-events"] == kinds["washer-soc-factor"] == "counter"
        assert kinds["washer-start"] == kinds["dryer.run_started_at"] == "epoch"
        assert kinds["dryer.cycles_completed"] == "counter"
        assert "shared-key" not in kinds

    @pytest.mark.parametrize("available", [False, True])
    def test_start_detects_connected_addon_without_loading_entities(
        self, api: Mock, monkeypatch: pytest.MonkeyPatch, available: bool
    ) -> None:
        """Only offer automatic setup for the connected installation."""
        metadata = Mock(return_value=Mock(json=lambda: {"available": available, "entities": []}))
        monkeypatch.setattr(guidedsetup.requests, "get", metadata)
        assert setup_state("remote-eos", 8503)["homeAssistantAvailable"] is available
        metadata.assert_called_once_with(
            "http://remote-eos:8503/v1/adapter/homeassistant/setup",
            params={"include_entities": False},
            timeout=10,
        )

    def test_profile_choices_come_from_connected_eos(
        self, api: Mock, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Keep manual entry available when only one profile catalog is reachable."""

        def profiles(url: str, **kwargs: Any) -> Mock:
            if url == "http://remote-eos:8503/v1/profile/battery":
                return Mock(json=lambda: [{"name": "my-lfp"}, None, {"name": 42}])
            raise requests.Timeout

        monkeypatch.setattr(guidedsetup.requests, "get", profiles)
        state = setup_state("remote-eos", 8503, "devices")
        assert state["profiles"] == {"battery": ["my-lfp"], "inverter": []}
        assert len(state["fields"]) == 4

    def test_lists_for_open_fields(
        self, api: Mock, config: dict[str, Any], monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Suggest known keys and PV entities without requiring an active HA connection."""
        config["measurement"].update(
            keys=["meter", "power", "production", "watthours", "grid"],
            channels={
                "meter": {"quantity": "cumulative_energy", "unit": "kWh"},
                "power": {"quantity": "power", "unit": "W"},
                "watthours": {"quantity": "cumulative_energy", "unit": "Wh"},
            },
            grid_import_emr_keys=["grid"],
            pv_production_emr_keys=["production"],
        )
        config["adapter"]["homeassistant"]["load_emr_entity_ids"] = ["sensor.house"]
        fields = setup_state("eos", 8503, "measurements")["fields"]
        load = next(field for field in fields if field["key"] == "measurement.load_emr_keys")
        assert load["options"] == ["meter", "sensor.house"]
        config["pvforecast"]["provider"] = "PVForecastHomeAssistant"
        config["adapter"]["homeassistant"]["homeassistant_entity_ids"] = ["sensor.pv"]
        monkeypatch.setattr(guidedsetup.requests, "get", Mock(return_value=Mock(status_code=404)))
        assert setup_state("eos", 8503, "pv")["entities"] == [
            {"id": "sensor.pv", "name": "sensor.pv", "kind": "state"}
        ]

    @pytest.mark.parametrize("available", [False, True])
    def test_location_import_availability(
        self, api: Mock, monkeypatch: pytest.MonkeyPatch, available: bool
    ) -> None:
        """Use the connected EOS server's add-on capability, even for an independent dashboard."""
        monkeypatch.setenv("SUPERVISOR_TOKEN", "" if available else "dashboard-only-token")
        metadata = Mock(return_value=Mock(json=lambda: {"available": available, "entities": []}))
        monkeypatch.setattr(guidedsetup.requests, "get", metadata)
        assert setup_state("remote-eos", 8503, "location")["canImportHomeLocation"] is available
        metadata.assert_called_once_with(
            "http://remote-eos:8503/v1/adapter/homeassistant/setup",
            params={"include_entities": False},
            timeout=10,
        )

    @pytest.mark.parametrize("entities", [{}, [None], [{"id": "sensor.partial"}]])
    def test_invalid_remote_catalog_keeps_manual_input(
        self, api: Mock, config: dict[str, Any], monkeypatch: pytest.MonkeyPatch, entities: Any
    ) -> None:
        """A malformed EOS metadata response leaves the existing entity IDs editable."""
        key = "load_emr_entity_ids"
        config["adapter"]["homeassistant"][key] = ["sensor.my_meter"]
        response = Mock(json=lambda: {"available": True, "entities": entities})
        monkeypatch.setattr(guidedsetup.requests, "get", Mock(return_value=response))
        state = setup_state("remote-eos", 8503, "homeassistant")
        assert state["entities"] == []
        field = next(field for field in state["fields"] if field["key"].endswith("." + key))
        assert field["value"] == ["sensor.my_meter"]
        assert not field["readonly"]

    def test_home_location_uses_one_sparse_update(
        self, config_eos: ConfigEOS, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Write both Supervisor coordinates together, retaining unrelated settings."""
        from fastapi.testclient import TestClient

        from akkudoktoreos.server import eos

        coordinates = {"latitude": -33.869, "longitude": 151.209}
        monkeypatch.setattr(eos, "home_coordinates", lambda: coordinates)
        config_eos.merge_settings_from_dict({"general": {"timezone_override": "Europe/Berlin"}})
        client = TestClient(eos.app)
        request = Mock(wraps=client.request)
        monkeypatch.setattr(guidedsetup.requests, "request", request)
        monkeypatch.setattr(guidedsetup.requests, "get", client.get)
        state = setup_action("eos", 8503, {"action": "import_home_location", "step": "location"})
        request.assert_called_once_with(
            "PUT", "http://eos:8503/v1/adapter/homeassistant/location", json=None, timeout=10
        )
        values = {field["key"]: field["value"] for field in state["fields"]}
        assert values["general.latitude"] == coordinates["latitude"]
        assert values["general.longitude"] == coordinates["longitude"]
        assert values["general.timezone_override"] == "Europe/Berlin"

    def test_confirm_coordinate_pair(
        self, config_eos: ConfigEOS, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Either apply both reviewed coordinates or keep the current location intact."""
        from akkudoktoreos.server.eos import app

        client = TestClient(app)
        request = Mock(wraps=client.request)
        monkeypatch.setattr(guidedsetup.requests, "request", request)
        monkeypatch.setattr(guidedsetup.requests, "get", client.get)
        action: dict[str, Any] = {
            "step": "location",
            "action": "apply_coordinates",
            "value": {"latitude": 51.48, "longitude": 0.0},
            "expectedValue": {"latitude": 52.52, "longitude": 13.405},
        }
        state = setup_action("eos", 8503, action)
        assert state["timezone"] == "Europe/London"
        assert [args.args[0] for args in request.call_args_list] == ["GET", "PUT"]
        assert request.call_args.kwargs["json"] == {"general": action["value"]}
        with pytest.raises(SetupError, match="suggestion_conflict"):
            setup_action("eos", 8503, action)
        assert request.call_args.args[0] == "GET"
        action["value"]["config_save_mode"] = "MANUAL"
        with pytest.raises(SetupError, match="invalid"):
            setup_action("eos", 8503, action)
        assert request.call_count == 3

    def test_older_eos_uses_entity_ids_as_catalog(
        self, api: Mock, config: dict[str, Any], monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Preserve entity lookup across domains when EOS only exposes IDs."""
        config["adapter"]["homeassistant"]["homeassistant_entity_ids"] = [
            "sensor.meter",
            "light.porch",
            "input_text.timezone",
            "sensor.eos_plan",
            "sensor.",
            ".missing_domain",
            "missing_separator",
            None,
        ]
        config["devices"]["batteries"] = [{"device_id": "legacy"}]
        config["devices"]["inverters"] = {"missing": None}
        config["devices"]["home_appliances"] = {
            "washer": {
                "cycles_completed_measurement_key": ["invalid"],
                "measurement_keys": ["washer.run_started_at", {}],
            },
            "dryer": {"measurement_keys": "dryer.cycles_completed"},
        }
        config["devices"]["measurement_keys"] = ["washer.run_started_at", 1, None]
        stored = {"legacy-soc-factor": "sensor.my_battery"}
        config["adapter"]["homeassistant"]["device_measurement_entity_ids"] = stored
        monkeypatch.setattr(guidedsetup.requests, "get", Mock(return_value=Mock(status_code=404)))
        state = setup_state("older-eos", 8503, "homeassistant")
        assert state["entities"] == [
            {"id": "sensor.meter", "kind": "state", "name": "sensor.meter"},
            {"id": "light.porch", "kind": "state", "name": "light.porch"},
            {"id": "input_text.timezone", "kind": "state", "name": "input_text.timezone"},
        ]
        field = next(
            field
            for field in state["fields"]
            if field["key"].endswith(".device_measurement_entity_ids")
        )
        assert field["keys"] == ["washer.run_started_at"]
        assert field["measurementKinds"] == {"washer.run_started_at": "epoch"}
        assert field["value"] == stored
        assert not field["readonly"]
        assert not setup_state("older-eos", 8503, "location")["canImportHomeLocation"]

    def test_unavailable_home_location_keeps_previous_settings(
        self, config_eos: ConfigEOS, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """A missing or invalid Supervisor response never triggers an EOS write."""
        from fastapi.testclient import TestClient

        from akkudoktoreos.server import eos

        original = (config_eos.general.latitude, config_eos.general.longitude)
        monkeypatch.setattr(eos, "home_coordinates", Mock(side_effect=eos.HomeAssistantUnavailable))
        client = TestClient(eos.app)
        failure = client.put("/v1/adapter/homeassistant/location")
        assert failure.status_code == 502
        assert failure.json()["title"] == "Home Assistant location unavailable"
        response = requests.Response()
        response.status_code = failure.status_code
        monkeypatch.setattr(guidedsetup.requests, "request", Mock(return_value=response))
        with pytest.raises(SetupError, match="location_unavailable"):
            setup_action("eos", 8503, {"action": "import_home_location", "step": "location"})
        assert (config_eos.general.latitude, config_eos.general.longitude) == original

    def test_selected_provider_and_secret(self, config: dict[str, Any], api: Mock) -> None:
        """Only show the selected provider's fields and conceal stored credentials."""
        config["pvforecast"]["provider"] = "PVForecastSolcast"
        config["pvforecast"]["solcast"]["api_key"] = "private-api-key"
        snapshot = setup_state("eos", 8503, "pv")
        fields = {field["key"]: field for field in snapshot["fields"]}
        assert snapshot["step"] == "pv"
        assert len(snapshot["steps"]) == 11
        assert fields["pvforecast.provider"]["kind"] == "select"
        assert fields["pvforecast.provider"]["nullable"]
        assert "PVForecastSolcast" in fields["pvforecast.provider"]["options"]
        assert fields["pvforecast.solcast.api_key"]["value"] is None
        assert fields["pvforecast.solcast.api_key"]["configured"]
        assert "private-api-key" not in json.dumps(snapshot)
        assert "pvforecast.vrm.token" not in fields

    @pytest.mark.parametrize(
        ("step", "key", "kind", "shape"),
        [
            ("location", "general.latitude", "number", None),
            ("devices", "devices.inverters", "json", "object"),
            ("measurements", "adapter.provider", "multiselect", None),
            ("weather", "weather.provider", "select", None),
            ("finish", "general.config_save_mode", "select", None),
        ],
    )
    def test_field_widgets(
        self, api: Mock, step: str, key: str, kind: str, shape: str | None
    ) -> None:
        """Return the appropriate input kind for each setting's type."""
        snapshot = setup_state("eos", 8503, step)
        field = next(field for field in snapshot["fields"] if field["key"] == key)
        assert field["kind"] == kind
        assert field.get("shape") == shape

    def test_update_refreshes_provider_fields(self, config: dict[str, Any], api: Mock) -> None:
        """Changing providers immediately exposes the newly applicable settings."""
        changed = {
            **config,
            "pvforecast": {**config["pvforecast"], "provider": "PVForecastSolcast"},
        }
        api.return_value.json.side_effect = [config, changed]
        state = setup_action(
            "eos",
            8503,
            {
                "step": "pv",
                "action": "update",
                "key": "pvforecast.provider",
                "value": "PVForecastSolcast",
            },
        )
        api.assert_called_with(
            "PUT",
            "http://eos:8503/v1/config/pvforecast/provider",
            json="PVForecastSolcast",
            timeout=10,
        )
        assert "pvforecast.solcast.api_key" in {field["key"] for field in state["fields"]}

    @pytest.mark.parametrize(
        "data",
        [
            {"step": "location", "action": "update", "key": "ems.mode", "value": "OPTIMIZATION"},
            {"step": "location", "action": "update", "key": "../file", "value": "save"},
            {"step": "location", "action": "update", "key": "general.latitude"},
            {"step": "location", "action": "save"},
            {"step": "weather", "action": "import_home_location"},
            {"step": "unknown", "action": "save"},
        ],
    )
    def test_invalid_input_never_writes(self, api: Mock, data: dict[str, Any]) -> None:
        """Reject unknown fields and actions outside the active step."""
        with pytest.raises(SetupError, match="invalid"):
            setup_action("eos", 8503, data)
        assert all(call.args[0] == "GET" for call in api.call_args_list)

    def test_mask_is_not_written(self, api: Mock, config: dict[str, Any]) -> None:
        """Leave the stored secret intact when a client submits its mask."""
        config["pvforecast"]["provider"] = "PVForecastSolcast"
        setup_action(
            "eos",
            8503,
            {"step": "pv", "action": "update", "key": "pvforecast.solcast.api_key", "value": "***"},
        )
        assert api.call_count == 1
        assert api.call_args.args[0] == "GET"

    def test_finish_saves_to_file(self, api: Mock) -> None:
        """Persist the completed configuration using the EOS file endpoint."""
        assert setup_action("eos", 8503, {"step": "finish", "action": "save"})["step"] == "finish"
        api.assert_called_once_with("PUT", "http://eos:8503/v1/config/file", json=None, timeout=10)

    def test_finish_reviews_current_settings_and_only_counts_entities(
        self, api: Mock, config: dict[str, Any]
    ) -> None:
        """Show live configuration values in the review and keep credentials and IDs private."""
        config["general"]["latitude"] = 48.123
        config["prediction"]["hours"] = 72
        config["pvforecast"]["provider"] = "PVForecastHomeAssistant"
        config["pvforecast"]["homeassistant"].update(
            base_url="https://private-home.example",
            token="private-token",
            entity_id="sensor.private",
        )
        config["adapter"]["homeassistant"]["device_measurement_entity_ids"] = {
            "private-soc-factor": "sensor.private"
        }
        config["adapter"]["homeassistant"]["grid_import_emr_entity_ids"] = ["sensor.private"]
        config["devices"]["batteries"] = {"private-unit": {"device_id": "private-unit"}}
        config["load"]["provider"] = "LoadImport"
        config["load"]["loadimport"].update(
            import_file_path="/private/forecast", import_json="private-data"
        )

        assert "summary" not in setup_state("eos", 8503, "location")
        snapshot = setup_state("eos", 8503, "finish")
        summary = snapshot["summary"]
        assert set(summary) == {s["id"] for s in snapshot["steps"]} - {"start", "finish"}
        assert all(summary.values())
        assert {"key": "general.latitude", "value": 48.123} in summary["location"]
        assert {"key": "prediction.hours", "value": 72} in summary["horizon"]
        assert {"key": "pvforecast.provider", "value": "PVForecastHomeAssistant"} in summary["pv"]
        assert {"key": "devices.batteries", "count": 1} in summary["devices"]
        assert {
            "key": "adapter.homeassistant.device_measurement_entity_ids",
            "count": 1,
        } in summary["homeassistant"]
        assert {
            "key": "adapter.homeassistant.grid_import_emr_entity_ids",
            "count": 1,
        } in summary["homeassistant"]
        assert "private" not in json.dumps(summary)

    def test_unavailable_eos(self, api: Mock) -> None:
        """Report a translatable error when the configuration server is unreachable."""
        api.side_effect = requests.ConnectionError("Connection refused")
        with pytest.raises(SetupError, match="unavailable") as error:
            setup_state("eos", 8503, "location")
        assert error.value.status_code == 502

    def test_incomplete_snapshot_prevents_writes(self, api: Mock) -> None:
        """Reject updates when EOS has only returned a partial configuration."""
        api.return_value.json.return_value = {"general": {}}
        with pytest.raises(SetupError, match="unavailable"):
            setup_action(
                "eos",
                8503,
                {"step": "location", "key": "general.latitude", "action": "update", "value": 35},
            )
        assert api.call_count == 1
        assert api.call_args.args[0] == "GET"

    def test_invalid_value_redacts_api_detail(self, api: Mock) -> None:
        """Keep submitted values and upstream validation details out of error responses."""
        api.side_effect = [api.return_value, Mock(status_code=422, text="submitted private value")]
        with pytest.raises(SetupError, match="^invalid$") as error:
            setup_action(
                "eos",
                8503,
                {"step": "location", "action": "update", "key": "general.latitude", "value": "bad"},
            )
        assert error.value.status_code == 422

    def test_roundtrip_existing_devices_and_planes(
        self, config_eos: ConfigEOS, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Configuration from the real API, including computed fields, stays editable."""
        from fastapi.testclient import TestClient

        from akkudoktoreos.server.eos import app

        config_eos.merge_settings_from_dict(
            {
                "devices": {
                    "batteries": {
                        "battery1": {
                            "device_id": "battery1",
                            "profile_adjustment": {"nominal_capacity_wh": 7000},
                        }
                    }
                },
                "pvforecast": {
                    "provider": "PVForecastAkkudoktor",
                    "planes": [{"name": "west", "peakpower": 3.2}],
                },
            }
        )
        monkeypatch.setattr(guidedsetup.requests, "request", TestClient(app).request)

        battery_key = "devices.batteries"
        batteries = next(
            field["value"]
            for field in setup_state("eos", 8503, "devices")["fields"]
            if field["key"] == battery_key
        )
        batteries["battery1"]["profile_adjustment"]["nominal_capacity_wh"] = 7700
        updated = setup_action(
            "eos",
            8503,
            {"step": "devices", "action": "update", "key": battery_key, "value": batteries},
        )
        battery_value = next(
            field["value"] for field in updated["fields"] if field["key"] == battery_key
        )
        assert battery_value["battery1"]["effective_nominal_capacity_wh"] == 7700

        plane_key = "pvforecast.planes"
        planes = next(
            field["value"]
            for field in setup_state("eos", 8503, "pv")["fields"]
            if field["key"] == plane_key
        )
        planes[0]["peakpower"] = 4.5
        updated = setup_action(
            "eos", 8503, {"step": "pv", "action": "update", "key": plane_key, "value": planes}
        )
        plane_value = next(
            field["value"] for field in updated["fields"] if field["key"] == plane_key
        )
        assert plane_value[0]["peakpower"] == 4.5
        assert plane_value[0]["name"] == "west"


class TestGuidedSetupSuggestions:
    """Editable proposals from Home Assistant that preserve the EOS configuration."""

    @pytest.fixture
    def suggestions_response(self, monkeypatch: pytest.MonkeyPatch) -> Mock:
        """Stub the discovery endpoint separately from the configuration endpoint."""
        discovery = Mock(return_value=Mock(status_code=200))
        monkeypatch.setattr(guidedsetup.requests, "get", discovery)
        return discovery

    @pytest.mark.parametrize("custom_location", [False, True])
    def test_suggest_from_connected_home_assistant(
        self,
        api: Mock,
        config: dict[str, Any],
        suggestions_response: Mock,
        custom_location: bool,
    ) -> None:
        """Respect a saved meter and custom coordinates while suggesting compatible defaults."""
        config["general"].update(
            latitude=-33.869
            if custom_location
            else GeneralSettings.model_fields["latitude"].default,
            longitude=GeneralSettings.model_fields["longitude"].default,
        )
        config["adapter"]["homeassistant"].update(
            grid_import_emr_entity_ids=["sensor.configured_grid"], grid_export_emr_entity_ids=None
        )
        original = deepcopy(config)
        home: HomeAssistantSetupSuggestions = {
            "available": True,
            "coordinates": {"latitude": 0.0, "longitude": 8.0},
            "meters": {
                "grid_import": ["sensor.other_grid"],
                "grid_export": [
                    "sensor.export",
                    "sensor.configured_grid",
                    "sensor.eos_plan",
                    "sensor.export",
                    "missing_id",
                ],
                "battery": ["sensor.other"],
            },
            "devices": [],
        }
        suggestions_response.return_value.json.return_value = home

        result = setup_suggestions("remote-eos", 8503)

        meter = "adapter.homeassistant.grid_export_emr_entity_ids"
        expected: dict[str, tuple[str, float | list[str]]] = {
            meter: ("homeassistant", ["sensor.export"]),
            "adapter.provider": ("measurements", ["HomeAssistant"]),
        }
        if not custom_location:
            expected.update(
                {"general.latitude": ("location", 0.0), "general.longitude": ("location", 8.0)}
            )
        assert result["available"] is True
        assert {
            suggestion["key"]: (suggestion["step"], suggestion["value"])
            for suggestion in result["suggestions"]
        } == expected
        assert {
            suggestion["key"]: suggestion["expectedValue"] for suggestion in result["suggestions"]
        } == {key: guidedsetup.get_nested_value(original, key.split(".")) for key in expected}
        suggestions_response.assert_called_once_with(
            "http://remote-eos:8503/v1/adapter/homeassistant/setup/suggestions", timeout=30
        )
        api.assert_called_once_with(
            "GET", "http://remote-eos:8503/v1/config", json=None, timeout=10
        )
        assert config == original

    def test_suggest_only_unambiguous_registered_device_measurements(
        self, api: Mock, config: dict[str, Any], suggestions_response: Mock
    ) -> None:
        """Add unique readings and preserve aliases, ambiguous matches and directional inputs."""
        config["devices"]["batteries"] = {
            "home-battery": {
                "measurement_keys": ["home-battery-soc", "home-battery-temp", "home-battery-power"],
                "measurement_key_soc_factor": "home-battery-soc",
                "measurement_key_temperature_degc": "home-battery-temp",
                "measurement_key_charge_power_w": "home-battery-power",
            },
            "shed-battery": {
                "measurement_keys": ["shed-battery-soc"],
                "measurement_key_soc_factor": "shed-battery-soc",
            },
            "keller_sud": {
                "measurement_keys": ["keller_sud-soc"],
                "measurement_key_soc_factor": "keller_sud-soc",
            },
            "other-battery": {
                "measurement_keys": ["other-battery-soc"],
                "measurement_key_soc_factor": "other-battery-soc",
            },
        }
        config["adapter"]["provider"] = ["NodeRED"]
        saved = {"home_battery_soc": "sensor.manual_soc"}
        config["adapter"]["homeassistant"]["device_measurement_entity_ids"] = saved
        home: HomeAssistantSetupSuggestions = {
            "available": True,
            "coordinates": None,
            "meters": {},
            "devices": [
                {
                    "name": "Home Battery",
                    "entities": [
                        {"id": "sensor.soc", "name": "SoC", "kind": "soc"},
                        {"id": "sensor.temp", "name": "Temperature", "kind": "temperature"},
                        {"id": "sensor.power", "name": "Power", "kind": "power"},
                    ],
                },
                {
                    "name": "Shed Battery",
                    "entities": [{"id": "sensor.shed_soc", "name": "Shed SoC", "kind": "soc"}],
                },
                {
                    "name": "Keller Süd",
                    "entities": [{"id": "sensor.south", "name": "South SoC", "kind": "soc"}],
                },
                {
                    "name": "Other Battery",
                    "entities": [
                        {"id": "sensor.factor1", "name": "Factor 1", "kind": "soc"},
                        {"id": "sensor.factor2", "name": "Factor 2", "kind": "soc"},
                    ],
                },
            ],
        }
        suggestions_response.return_value.json.return_value = home

        assert setup_suggestions("remote-eos", 8503)["suggestions"] == [
            {
                "step": "homeassistant",
                "key": "adapter.homeassistant.device_measurement_entity_ids",
                "expectedValue": saved,
                "value": {
                    **saved,
                    "home-battery-temp": "sensor.temp",
                    "shed-battery-soc": "sensor.shed_soc",
                    "keller_sud-soc": "sensor.south",
                },
            }
        ]
        assert saved == {"home_battery_soc": "sensor.manual_soc"}
        assert api.call_count == 1 and api.call_args.args[0] == "GET"
        home["devices"].append({"name": "Keller Sud", "entities": []})
        mapping = setup_suggestions("remote-eos", 8503)["suggestions"][0]["value"]
        assert isinstance(mapping, dict) and "keller_sud-soc" not in mapping

    @pytest.mark.parametrize("concurrent_change", [False, True])
    def test_apply_suggestion_checks_saved_mapping(
        self, api: Mock, config: dict[str, Any], concurrent_change: bool
    ) -> None:
        """Reject confirmation when a saved field changed after discovery."""
        field = "device_measurement_entity_ids"
        old = {"battery-soc": "sensor.old"}
        config["adapter"]["homeassistant"][field] = (
            {"battery-soc": "sensor.newer"} if concurrent_change else old
        )
        proposed = {**old, "battery-temp": "sensor.suggested"}
        action = {
            "action": "update",
            "step": "homeassistant",
            "key": f"adapter.homeassistant.{field}",
            "expectedValue": old,
            "value": proposed,
        }

        if concurrent_change:
            with pytest.raises(SetupError, match="suggestion_conflict") as error:
                setup_action("eos", 8503, action)
            assert error.value.status_code == 409
            api.assert_called_once_with("GET", "http://eos:8503/v1/config", json=None, timeout=10)
        else:
            setup_action("eos", 8503, action)
            api.assert_called_with(
                "PUT",
                f"http://eos:8503/v1/config/adapter/homeassistant/{field}",
                json=proposed,
                timeout=10,
            )

    @pytest.mark.parametrize("status", [200, 404])
    def test_suggestions_unavailable(
        self, api: Mock, suggestions_response: Mock, status: int
    ) -> None:
        """Leave manual setup available for disconnected Home Assistant and older EOS versions."""
        suggestions_response.return_value.status_code = status
        suggestions_response.return_value.json.return_value = {
            "available": False,
            "coordinates": None,
            "meters": {},
            "devices": [],
        }
        if status == 404:
            suggestions_response.return_value.raise_for_status.side_effect = requests.HTTPError()

        assert setup_suggestions("remote-eos", 8503) == {"available": False, "suggestions": []}
        api.assert_not_called()


class TestGuidedSetupDeviceDiscovery:
    """Discovery finds candidates and prepares editable drafts."""

    @pytest.fixture
    def battery(self) -> DiscoveredSetupDevice:
        """A device whose Home Assistant name differs from the EOS target."""
        return {
            "id": "homeassistant:stable-id",
            "name": "Utility room storage",
            "manufacturer": "Example",
            "model": "Storage 4",
            "host": None,
            "source": "homeassistant",
            "entities": [
                {"id": "sensor.room_charge", "name": "Charge", "kind": "soc"},
                {"id": "sensor.room_temperature", "name": "Temperature", "kind": "temperature"},
                {"id": "sensor.room_power", "name": "Power", "kind": "power"},
            ],
        }

    @pytest.fixture
    def sensor_assignment(
        self,
        api: Mock,
        config: dict[str, Any],
        battery: DiscoveredSetupDevice,
        monkeypatch: pytest.MonkeyPatch,
    ) -> dict[str, Any]:
        """Configure free, already mapped, and ambiguous keys with a mocked inventory."""
        config["devices"]["batteries"] = {
            "battery-1": {
                "measurement_keys": [
                    "charge-level",
                    "temperature",
                    "charge-power",
                    "discharge-power",
                    "shared-event",
                ],
                "measurement_key_soc_factor": "charge-level",
                "measurement_key_temperature_degc": "temperature",
                "measurement_key_charge_power_w": "charge-power",
                "measurement_key_discharge_power_w": "discharge-power",
                "measurement_key_full_charge_completed": "shared-event",
            },
            "battery-2": {
                "measurement_keys": ["spare-temp", "shared_event"],
                "measurement_key_soc_factor": "shared_event",
                "measurement_key_temperature_degc": "spare-temp",
            },
        }
        config["adapter"]["homeassistant"]["device_measurement_entity_ids"] = {
            "charge_level": "sensor.manual_charge"
        }
        home_device = {
            **battery,
            "entities": [
                *battery["entities"],
                {
                    "id": "sensor.room_charge_power",
                    "name": "Charge power",
                    "kind": "positive_power",
                },
                {"id": "sensor.room_percent", "name": "Charge percentage", "kind": "number"},
                {"id": "binary_sensor.room_active", "name": "Active", "kind": "boolean"},
            ],
            "profiles": [],
        }
        other_device = {
            **home_device,
            "id": "homeassistant:other-device",
            "entities": [{"id": "sensor.other_power", "name": "Other power", "kind": "power"}],
        }
        discovery = Mock(return_value=Mock(json=lambda: [home_device, other_device]))
        monkeypatch.setattr(guidedsetup.requests, "get", discovery)
        return {
            "action": "assign_sensor",
            "step": "devices",
            "deviceId": battery["id"],
            "entityId": "sensor.room_charge_power",
            "targetId": "battery-1",
            "measurementKey": "charge-power",
        }

    @pytest.mark.usefixtures("sensor_assignment")
    def test_inventory_lists_free_unambiguous_measurements(
        self, api: Mock, config: dict[str, Any]
    ) -> None:
        """Expose safe registered input keys, including non-battery measurements."""
        config["devices"]["home_appliances"] = {
            "washer": {"measurement_keys": ["washer.cycles_completed", "washer.run_started_at"]},
        }
        inventory = guidedsetup.setup_devices("eos", 8503)
        assert [
            (target["deviceId"], target["key"], target["kind"])
            for target in inventory["measurementTargets"]
        ] == [
            ("battery-1", "charge-power", "power"),
            ("battery-1", "discharge-power", "power"),
            ("battery-1", "temperature", "temperature"),
            ("battery-2", "spare-temp", "temperature"),
            ("washer", "washer.cycles_completed", "counter"),
            ("washer", "washer.run_started_at", "epoch"),
        ]
        api.assert_called_once_with("GET", "http://eos:8503/v1/config", json=None, timeout=10)
        state = setup_state("eos", 8503, "devices")
        assert state["measurementTargets"] == inventory["measurementTargets"]
        assert state["targets"] == inventory["targets"] == ["battery-1", "battery-2"]
        config["devices"]["batteries"]["battery1"] = {
            "measurement_keys": ["extra-soc"],
            "measurement_key_soc_factor": "extra-soc",
        }
        assert setup_state("eos", 8503, "devices")["targets"] == ["battery-2"]
        config["adapter"]["homeassistant"]["device_measurement_entity_ids"] = None
        assert {"deviceId": "battery-1", "key": "charge-level", "kind": "soc"} in setup_state(
            "eos", 8503, "devices"
        )["measurementTargets"]

    def test_assign_sensor_prepares_only_the_selected_draft(
        self, api: Mock, config: dict[str, Any], sensor_assignment: dict[str, Any]
    ) -> None:
        """Map one explicitly chosen power input while preserving previously saved values."""
        original = deepcopy(config)
        result = setup_action("eos", 8503, sensor_assignment)

        assert result == {
            "available": True,
            "suggestions": [
                {
                    "step": "homeassistant",
                    "key": "adapter.homeassistant.device_measurement_entity_ids",
                    "value": {
                        "charge_level": "sensor.manual_charge",
                        "charge-power": "sensor.room_charge_power",
                    },
                    "expectedValue": {"charge_level": "sensor.manual_charge"},
                },
            ],
        }
        assert config == original
        api.assert_called_once_with("GET", "http://eos:8503/v1/config", json=None, timeout=10)

    @pytest.mark.parametrize(
        ("overrides", "code", "status"),
        [
            ({"deviceId": "network:192.168.1.10"}, "invalid", 400),
            ({"measurementKey": None}, "invalid", 400),
            (
                {"entityId": "sensor.other_power"},
                "sensor_assignment_unavailable",
                409,
            ),
            ({"targetId": "battery-2"}, "sensor_assignment_unavailable", 409),
            ({"measurementKey": "temperature"}, "sensor_assignment_unavailable", 409),
            ({"entityId": "sensor.room_percent"}, "sensor_assignment_unavailable", 409),
            ({"entityId": "binary_sensor.room_active"}, "invalid", 400),
            (
                {"entityId": "sensor.room_charge", "measurementKey": "charge-level"},
                "sensor_assignment_unavailable",
                409,
            ),
        ],
    )
    def test_assign_sensor_rejects_invalid_or_unavailable_choices(
        self,
        api: Mock,
        config: dict[str, Any],
        sensor_assignment: dict[str, Any],
        overrides: dict[str, Any],
        code: str,
        status: int,
    ) -> None:
        """Reject forged or incompatible selections before they reach a setup draft."""
        original = deepcopy(config)
        with pytest.raises(SetupError, match=code) as exc:
            setup_action("eos", 8503, {**sensor_assignment, **overrides})

        assert exc.value.status_code == status
        assert config == original
        if status == 400:
            api.assert_not_called()
        else:
            api.assert_called_once_with("GET", "http://eos:8503/v1/config", json=None, timeout=10)

    def test_select_device_prepares_draft_without_a_write(
        self,
        api: Mock,
        config: dict[str, Any],
        battery: DiscoveredSetupDevice,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """Use the exact source ID and keep configured and directional inputs intact."""
        config["devices"]["batteries"] = {
            "battery-1": {
                "measurement_keys": ["charge-level", "temperature", "charge-power"],
                "measurement_key_soc_factor": "charge-level",
                "measurement_key_temperature_degc": "temperature",
                "measurement_key_charge_power_w": "charge-power",
            },
        }
        saved = {"charge_level": "sensor.manual_charge"}
        config["adapter"]["homeassistant"]["device_measurement_entity_ids"] = saved
        discovery = Mock(return_value=Mock(json=lambda: [{**battery, "profiles": []}]))
        monkeypatch.setattr(guidedsetup.requests, "get", discovery)

        assert setup_action(
            "eos",
            8503,
            {
                "action": "suggest_device",
                "step": "devices",
                "deviceId": battery["id"],
                "targetId": "battery-1",
            },
        ) == {
            "available": True,
            "suggestions": [
                {
                    "step": "homeassistant",
                    "key": "adapter.homeassistant.device_measurement_entity_ids",
                    "value": {**saved, "temperature": "sensor.room_temperature"},
                    "expectedValue": saved,
                }
            ],
        }
        assert saved == {"charge_level": "sensor.manual_charge"}
        discovery.assert_called_once_with("http://eos:8503/v1/adapter/setup/devices", timeout=30)
        api.assert_called_once_with("GET", "http://eos:8503/v1/config", json=None, timeout=10)

    @pytest.mark.parametrize(
        ("device_id", "target_id", "reads_configuration"),
        [
            ("network:192.168.1.10", "battery-1", False),
            ("homeassistant:stable-id", "Battery 1", True),
        ],
    )
    def test_reject_invalid_mapping_before_discovery(
        self,
        api: Mock,
        config: dict[str, Any],
        monkeypatch: pytest.MonkeyPatch,
        device_id: str,
        target_id: str,
        reads_configuration: bool,
    ) -> None:
        """Reject a network source or an ID that only resembles a target."""
        config["devices"]["batteries"] = {
            "battery-1": {
                "measurement_keys": ["charge-level"],
                "measurement_key_soc_factor": "charge-level",
            },
        }
        discovery = Mock()
        monkeypatch.setattr(guidedsetup.requests, "get", discovery)

        with pytest.raises(SetupError, match="invalid") as exc:
            setup_action(
                "eos",
                8503,
                {
                    "action": "suggest_device",
                    "step": "devices",
                    "deviceId": device_id,
                    "targetId": target_id,
                },
            )
        assert exc.value.status_code == 400
        if reads_configuration:
            api.assert_called_once_with("GET", "http://eos:8503/v1/config", json=None, timeout=10)
        else:
            api.assert_not_called()
        discovery.assert_not_called()

    def test_core_discovery_uses_selected_sources_and_exact_profile_models(
        self, battery: DiscoveredSetupDevice, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Use HA by default, scan only when selected, and match declared models."""
        network_device: DiscoveredSetupDevice = {
            **battery,
            "id": "network:192.168.1.10",
            "source": "network",
            "name": "Local storage",
            "model": "Storage 4.0",
            "host": "192.168.1.10",
            "entities": [],
        }
        home_assistant = Mock(return_value=[battery])
        network = Mock(return_value=[network_device])
        store = Mock(
            list_profiles=Mock(
                side_effect=lambda model: (
                    [SimpleNamespace(name="storage-4"), SimpleNamespace(name="storage-40")]
                    if model is BatteryProfileSettings
                    else []
                )
            ),
            load=Mock(
                side_effect=lambda model, name: SimpleNamespace(
                    battery_model="Example Storage 4" if name == "storage-4" else "Storage 40"
                )
            ),
        )
        monkeypatch.setattr(setupdiscovery, "discover_setup_homeassistant_devices", home_assistant)
        monkeypatch.setattr(setupdiscovery, "discover_setup_network_devices", network)
        monkeypatch.setattr(setupdiscovery, "get_profile_store", lambda: store)
        app = FastAPI()
        register_problem_handlers(app)
        app.include_router(setupdiscovery.router)
        client = TestClient(app)
        endpoint = "/v1/adapter/setup/devices"
        home_result = {**battery, "profiles": [{"kind": "battery", "name": "storage-4"}]}
        network_result = {**network_device, "profiles": []}

        inventory = client.get(endpoint, params={"include_network": "true", "host": "192.168.1.10"})
        assert inventory.status_code == 200
        assert inventory.json() == [home_result]
        assert inventory.headers["Cache-Control"] == "no-store"
        form = client.post(endpoint, data={"host": "192.168.1.10"})
        assert form.status_code in {415, 422}
        non_json_request = client.post(
            endpoint,
            json={"host": "192.168.1.10"},
            headers={"content-type": "application/example+json"},
        )
        assert non_json_request.status_code == 415
        assert non_json_request.headers["content-type"] == "application/problem+json"
        network.assert_not_called()

        scan = client.post(endpoint, json={"include_network": True})
        assert scan.status_code == 200
        assert scan.json() == [network_result, home_result]
        assert scan.headers["Cache-Control"] == "no-store"
        manual = client.post(endpoint, json={"host": "192.168.1.10"})
        assert manual.status_code == 200
        assert manual.json() == [network_result]
        assert home_assistant.call_count == 2
        assert network.call_args_list == [call(None), call("192.168.1.10")]


class TestGuidedSetupCatalogs:
    """Every published language can render every supported setup field and step."""

    def test_complete_translations(self) -> None:
        """Require complete strings in every language for all steps and conditional fields."""
        from importlib.resources import files

        from akkudoktoreos.server.dash.wizard import WIZARD_STEPS

        def translation_keys(node: dict[str, Any]) -> set[tuple[str, ...]]:
            """Return all translation key paths in the catalog."""
            keys: set[tuple[str, ...]] = set()
            for key, value in node.items():
                if isinstance(value, dict):
                    keys.update((key, *child) for child in translation_keys(value))
                else:
                    assert isinstance(value, str) and value.strip(), key
                    keys.add((key,))
            return keys

        directory = files("akkudoktoreos.server.dash").joinpath("assets", "setup", "locale")
        languages = json.loads(directory.joinpath("languages.json").read_text(encoding="utf-8"))
        assert {"en", "de"} <= set(languages)
        english = json.loads(directory.joinpath("en.json").read_text(encoding="utf-8"))
        expected = translation_keys(english)
        field_names = {name for step in WIZARD_STEPS for name in step.config_names}
        for step in WIZARD_STEPS:
            for choice in step.choices:
                for names in choice.config_names.values():
                    field_names.update(names)
        for language in languages:
            catalog = json.loads(directory.joinpath(f"{language}.json").read_text(encoding="utf-8"))
            assert translation_keys(catalog) == expected
            assert set(catalog["steps"]) == {step.id for step in WIZARD_STEPS}
            assert field_names <= set(catalog["fields"])


class TestGuidedSetupRoutes:
    """The dashboard, static setup assets and data share the Home Assistant ingress prefix."""

    def test_ingress_navigation_and_actions(
        self, api: Mock, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
    ) -> None:
        """Follow the setup link through Home Assistant ingress and reject non-JSON writes."""
        from urllib.parse import parse_qs, urljoin, urlsplit

        from bs4 import BeautifulSoup

        from akkudoktoreos.server.dash import context, footer

        monkeypatch.setenv("EOS_CONFIG_DIR", str(tmp_path))
        monkeypatch.setenv("EOS_DIR", str(tmp_path))
        monkeypatch.setenv("EOS_SERVER__EOSDASH_SESSKEY", "test-only-signing-key")

        from akkudoktoreos.server import eosdash

        monkeypatch.setattr(footer, "get_alive", lambda *_: "alive")
        monkeypatch.setattr(context, "ROOT_PATH", "/")
        ingress = "/api/hassio_ingress/test-token"
        # Supervisor strips the external prefix before forwarding each request.
        client = TestClient(eosdash.app, headers={"X-Ingress-Path": ingress})
        dashboard = client.get("/")
        assert dashboard.status_code == 200
        root = BeautifulSoup(dashboard.text, "html.parser")
        link = root.find("a", string="Guided setup")
        assert link is not None
        launch_url = urljoin(f"{ingress}/", str(link["href"]))
        launch = urlsplit(launch_url)
        assert launch.path == f"{ingress}/eosdash/setup/"
        versions = parse_qs(launch.query).get("v")
        assert versions, "The setup link must bypass the page cached before the upgrade"
        assert not link.has_attr("hx-get")

        index = client.get(launch_url.removeprefix(ingress))
        assert index.status_code == 200
        assert index.headers["Cache-Control"] == "no-store"
        markup = BeautifulSoup(index.text, "html.parser")
        dashboard_link = markup.select_one("a#dashboard")
        favicon = markup.select_one('link[rel="icon"]')
        assert dashboard_link is not None and dashboard_link["href"] == f"{ingress}/"
        assert favicon is not None and favicon["href"] == f"{ingress}/favicon.ico"
        script = markup.select_one('script[type="module"]')
        stylesheet = markup.select_one('link[rel="stylesheet"]')
        assert script is not None and stylesheet is not None
        asset_base = f"{launch.path}assets/{versions[0]}/"
        assert urljoin(launch_url, str(script["src"])) == f"{asset_base}setup.js"
        assert urljoin(launch_url, str(stylesheet["href"])) == f"{asset_base}setup.css"
        asset_path = asset_base.removeprefix(ingress)
        for name in (
            "setup.js",
            "structured.js",
            "entities.js",
            "devices.js",
            "elements.js",
            "setup.css",
        ):
            asset = client.get(f"{asset_path}{name}")
            assert asset.status_code == 200
            assert asset.headers["Cache-Control"] == "no-cache"
        assert client.get(f"{asset_path}locale/de.json").json()["ui"]["language"] == "Sprache"
        assert client.get("/eosdash/setup/assets/stale/setup.js").status_code == 404
        assert client.get("/eosdash/setup/setup.js").headers["Cache-Control"] == "no-cache"

        snapshot = client.get("/eosdash/setup/state", params={"step": "location"})
        assert snapshot.status_code == 200
        assert snapshot.json()["step"] == "location"
        assert snapshot.headers["Cache-Control"] == "no-store"
        call_count = api.call_count
        monkeypatch.setattr(guidedsetup.requests, "get", Mock(return_value=Mock(status_code=404)))
        suggestions = client.get("/eosdash/setup/suggestions")
        assert suggestions.status_code == 200
        assert suggestions.json() == {"available": False, "suggestions": []}
        assert suggestions.headers["Cache-Control"] == "no-store"
        assert api.call_count == call_count

        inventory = Mock(return_value=Mock(status_code=200, json=lambda: []))
        discovery = Mock(return_value=Mock(status_code=200, json=lambda: []))
        monkeypatch.setattr(guidedsetup.requests, "get", inventory)
        monkeypatch.setattr(guidedsetup.requests, "post", discovery)
        devices = client.get(
            "/eosdash/setup/devices", params={"include_network": "true", "host": "192.168.1.10"}
        )
        assert devices.status_code == 200
        assert devices.headers["Cache-Control"] == "no-store"
        assert devices.json() == {"devices": [], "targets": [], "measurementTargets": []}
        assert inventory.call_args.args[0].endswith("/v1/adapter/setup/devices")
        assert not inventory.call_args.kwargs.get("params")
        discovery.assert_not_called()

        rejected = client.post("/eosdash/setup/devices", data={"host": "192.168.1.10"})
        assert rejected.status_code == 415
        discovery.assert_not_called()
        for payload in ({"include_network": True}, {"host": "192.168.1.10"}):
            devices = client.post("/eosdash/setup/devices", json=payload)
            assert devices.status_code == 200
            assert devices.headers["Cache-Control"] == "no-store"
            assert devices.json() == {"devices": [], "targets": [], "measurementTargets": []}
            assert discovery.call_args.args[0].endswith("/v1/adapter/setup/devices")
            assert discovery.call_args.kwargs["json"] == payload
            assert api.call_args.args[0] == "GET"
        discovery.return_value.status_code = 422
        invalid_host = client.post("/eosdash/setup/devices", json={"host": "example.com"})
        assert invalid_host.status_code == 422
        assert invalid_host.json() == {"error": "invalid_host"}

        call_count = api.call_count
        rejected = client.post("/eosdash/setup/action", data={"action": "save", "step": "finish"})
        assert rejected.status_code == 415
        assert api.call_count == call_count
