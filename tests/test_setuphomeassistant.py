"""Home Assistant metadata used by the guided setup."""

import json
from typing import Any
from unittest.mock import MagicMock, Mock

import pytest
import requests

from akkudoktoreos.adapter import setuphomeassistant
from akkudoktoreos.config.config import ConfigEOS
from akkudoktoreos.server.dash import guidedsetup


@pytest.fixture
def supervisor(monkeypatch: pytest.MonkeyPatch) -> Mock:
    """Supply an add-on token and intercept calls to the local Supervisor."""
    monkeypatch.setenv("SUPERVISOR_TOKEN", "test-token")
    get = Mock(return_value=Mock(status_code=200))
    monkeypatch.setattr(setuphomeassistant.requests, "get", get)
    return get


@pytest.fixture
def websocket(monkeypatch: pytest.MonkeyPatch) -> Mock:
    """Simulate a connection on the local Supervisor socket."""
    sock = MagicMock()
    monkeypatch.setattr(setuphomeassistant.socket, "create_connection", Mock(return_value=sock))
    connection = MagicMock()
    connection.__enter__.return_value = connection
    monkeypatch.setattr(setuphomeassistant, "connect", Mock(return_value=connection))
    return connection


class TestHomeCoordinates:
    """Only valid, complete coordinates from Home Assistant reach the location step."""

    @pytest.mark.parametrize(("latitude", "longitude"), [(0, 0), (-90, 180), (47.5, 11.6)])
    def test_reads_both_coordinates(
        self, supervisor: Mock, latitude: float, longitude: float
    ) -> None:
        """Accept zero, boundaries and fractional degrees while discarding unrelated data."""
        supervisor.return_value.json.return_value = {
            "latitude": latitude,
            "longitude": longitude,
            "location_name": "Private address",
        }
        assert setuphomeassistant.home_coordinates() == {
            "latitude": latitude,
            "longitude": longitude,
        }
        supervisor.assert_called_once_with(
            "http://supervisor/core/api/config",
            headers={"Authorization": "Bearer test-token"},
            timeout=5,
            allow_redirects=False,
        )

    @pytest.mark.parametrize(
        "payload",
        [
            {},
            [],
            {"latitude": 51},
            {"latitude": True, "longitude": 1},
            {"latitude": float("nan"), "longitude": 1},
            {"latitude": 90.01, "longitude": 1},
            {"latitude": 51, "longitude": -180.01},
            {"latitude": 51, "longitude": float("inf")},
        ],
    )
    def test_invalid_coordinates(self, supervisor: Mock, payload: Any) -> None:
        """Reject a partial or out-of-range pair instead of substituting zero."""
        supervisor.return_value.json.return_value = payload
        with pytest.raises(setuphomeassistant.HomeAssistantUnavailable):
            setuphomeassistant.home_coordinates()

    def test_no_supervisor(self, supervisor: Mock, monkeypatch: pytest.MonkeyPatch) -> None:
        """Avoid a network request on standalone installations."""
        monkeypatch.delenv("SUPERVISOR_TOKEN")
        with pytest.raises(setuphomeassistant.HomeAssistantUnavailable):
            setuphomeassistant.home_coordinates()
        assert setuphomeassistant.setup_entities() == []
        supervisor.assert_not_called()


class TestSetupEntities:
    """The catalog describes input entities without exposing their states."""

    @pytest.mark.parametrize(
        ("entity_id", "state", "attributes", "kind"),
        [
            ("counter.dishwasher", "unavailable", {}, "counter"),
            ("counter.dishwasher", "-1", {}, "number"),
            ("counter.dishwasher", "0", {}, "counter"),
            ("sensor.cycles_completed", "12", {}, "counter"),
            ("input_number.battery_full_charge_completed", "4.0", {}, "counter"),
            ("sensor.programs", "0", {"unit_of_measurement": "cycles"}, "counter"),
            ("sensor.dishwasher", "3", {"friendly_name": "Zähler Spülmaschine"}, "counter"),
            ("sensor.cycle_counter", "1.5", {}, "number"),
            ("sensor.energy_counter", "7", {"unit_of_measurement": "kWh"}, "number"),
            ("sensor.counter", "17", {"device_class": "humidity"}, "number"),
            ("sensor.unknown_count", "unavailable", {}, "state"),
            ("sensor.temperature", "18", {}, "number"),
            ("sensor.dishwasher_start_unix", "1796944500", {}, "epoch"),
            ("input_number.run_epoch", "0", {"unit_of_measurement": "s"}, "epoch"),
            ("sensor.start", "1796944500.25", {"friendly_name": "Start (Unixzeit)"}, "epoch"),
            ("sensor.elapsed", "1800", {"unit_of_measurement": "s"}, "number"),
            ("sensor.epoch_ms", "0", {}, "number"),
            ("sensor.epoch", "1796944500000", {}, "number"),
            ("sensor.epoch", "1", {"unit_of_measurement": "ms"}, "number"),
            ("sensor.unix", "1", {"device_class": "duration"}, "number"),
            ("sensor.unix", "nan", {}, "state"),
            ("sensor.unix", "2026-12-10T12:15:00Z", {"device_class": "timestamp"}, "state"),
        ],
    )
    def test_completion_and_start_measurements(
        self, supervisor: Mock, entity_id: str, state: str, attributes: dict[str, str], kind: str
    ) -> None:
        """Offer completion counters and Unix seconds only with compatible measurement semantics."""
        supervisor.return_value.json.return_value = [
            {"entity_id": entity_id, "state": state, "attributes": attributes}
        ]
        assert setuphomeassistant.setup_entities() == [
            {"id": entity_id, "name": attributes.get("friendly_name", entity_id), "kind": kind}
        ]

    def test_semantics_and_private_attributes(self, supervisor: Mock) -> None:
        """Keep precise units, skip EOS outputs and avoid exposing raw states or attributes."""
        states = [
            ("sensor.meter", "kWh", "energy", "total_increasing", "energy"),
            ("sensor.interval", "kWh", "energy", "measurement", "number"),
            ("sensor.wh", "Wh", "energy", "total_increasing", "energy_wh"),
            ("sensor.capacity", "Wh", "energy_storage", "measurement", "energy_wh"),
            ("sensor.solar_power", "W", "power", "measurement", "power"),
            ("sensor.solar_kw", "kW", "power", "measurement", "number"),
            ("sensor.temp", "°C", "temperature", "measurement", "temperature"),
            ("sensor.battery_soc_factor", None, None, "measurement", "soc"),
            ("sensor.battery_soc_percent", "%", "battery", "measurement", "number"),
            ("sensor.battery_soc_factor_percent", "%", "battery", "measurement", "number"),
            ("input_boolean.charge_allowed", None, None, None, "boolean"),
            ("binary_sensor.connected", None, None, None, "boolean"),
            ("switch.charger", None, None, None, "boolean"),
            ("sensor.unknown", None, None, None, "state"),
            ("camera.garden", None, None, None, "state"),
            ("input_select.mode", None, None, None, "state"),
            ("input_text.label", None, None, None, "state"),
        ]
        payload = [
            {
                "entity_id": key,
                "state": "unavailable",
                "attributes": {
                    "friendly_name": key + " label",
                    "unit_of_measurement": unit,
                    "device_class": device_class,
                    "state_class": state_class,
                    "other": "sensitive",
                },
            }
            for key, unit, device_class, state_class, kind in states
        ]
        payload.extend(
            [
                {"entity_id": "sensor.eos_plan"},
                {"entity_id": "missing_separator"},
                {"entity_id": "sensor."},
                {"entity_id": ".missing_domain"},
            ]
        )
        supervisor.return_value.json.return_value = payload
        entities = setuphomeassistant.setup_entities()
        assert {entry["id"]: entry["kind"] for entry in entities} == {
            key: kind for key, _, _, _, kind in states
        }
        assert all(set(entry) == {"id", "kind", "name"} for entry in entities)
        assert all(entry["name"] == entry["id"] + " label" for entry in entities)
        assert "sensitive" not in json.dumps(entities)

    @pytest.mark.parametrize(
        ("minimum", "step", "value", "kind"),
        [
            (0, 1, "7", "integer"),
            (1.0, 2.0, "unknown", "integer"),
            (-1, 0.1, "1", "number"),
            (-5, 1, "-2", "number"),
            (-5, 1, "unknown", "number"),
            (0.5, 1, "1.5", "number"),
            (0, 1, "0.5", "number"),
            (0, False, "1", "number"),
            (None, 1, "1", "number"),
        ],
    )
    def test_integer_helper(
        self, supervisor: Mock, minimum: object, step: object, value: str, kind: str
    ) -> None:
        """Only number helpers with an integer range and step imply integer input."""
        supervisor.return_value.json.return_value = [
            {
                "entity_id": "input_number.devices",
                "state": value,
                "attributes": {"min": minimum, "step": step},
            }
        ]
        assert setuphomeassistant.setup_entities()[0]["kind"] == kind

    def test_unavailable_supervisor(self, supervisor: Mock) -> None:
        """Allow manual input even when the states endpoint fails."""
        supervisor.side_effect = requests.Timeout()
        assert setuphomeassistant.setup_entities() == []
        with pytest.raises(setuphomeassistant.HomeAssistantUnavailable):
            setuphomeassistant.home_coordinates()
        supervisor.side_effect = None
        supervisor.return_value.status_code = 403
        assert setuphomeassistant.setup_entities() == []

    @pytest.mark.parametrize(
        ("state", "compatible"),
        [
            ("0", True),
            ("1", True),
            ("0.755", True),
            ("75", False),
            ("-0.01", False),
            ("nan", False),
            ("inf", False),
            ("unavailable", True),
        ],
    )
    def test_soc_factor_range(self, supervisor: Mock, state: str, compatible: bool) -> None:
        """Only offer known numeric SoC readings inside the interval EOS accepts."""
        supervisor.return_value.json.return_value = [
            {"entity_id": "sensor.battery_soc_factor", "state": state, "attributes": {}}
        ]
        assert (setuphomeassistant.setup_entities()[0]["kind"] == "soc") is compatible

    @pytest.mark.parametrize(
        ("unit", "state", "kind"),
        [
            ("Wh", "11", "positive_integer_wh"),
            ("Wh", "0", "energy_wh"),
            ("Wh", "12.5", "energy_wh"),
            ("kW", "3", "number"),
            ("W", "300", "positive_power"),
            ("W", "-300", "power"),
            ("W", "0", "power"),
            ("%", "42", "number"),
        ],
    )
    def test_numeric_config_types(self, supervisor: Mock, unit: str, state: str, kind: str) -> None:
        """Only match whole positive Wh to integer capacities and unitless counts to limits."""
        supervisor.return_value.json.return_value = [
            {
                "entity_id": "input_number.battery",
                "state": state,
                "attributes": {"min": 0, "step": 1, "unit_of_measurement": unit},
            }
        ]
        assert setuphomeassistant.setup_entities()[0]["kind"] == kind

    def test_step_shares_catalog(
        self, supervisor: Mock, config_eos: ConfigEOS, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Request one catalog per HA step and keep stored values and EOS-only outputs."""
        from fastapi.testclient import TestClient

        from akkudoktoreos.server.eos import app

        config = config_eos.model_dump(mode="json")
        ha = config["adapter"]["homeassistant"]
        ha["homeassistant_entity_ids"] = ["camera.garden", "sensor.power", "sensor.eos_plan"]
        ha["load_emr_entity_ids"] = ["sensor.stored_manual_id"]
        ha["eos_solution_entity_ids"] = ["sensor.eos_solution"]
        monkeypatch.setattr(guidedsetup, "_request", lambda *args, **kwargs: config)
        # Send only the dashboard requests to EOS. The EOS process contacts the
        # Supervisor through the HTTP mock with its own add-on credentials.
        monkeypatch.setattr(guidedsetup, "requests", Mock(get=TestClient(app).get))
        supervisor.reset_mock()
        supervisor.return_value.json.return_value = [
            {
                "entity_id": "sensor.power",
                "attributes": {"unit_of_measurement": "W", "friendly_name": "Power"},
            }
        ]
        assert "entities" not in guidedsetup.setup_state("eos", 8503, "location")
        state = guidedsetup.setup_action(
            "eos",
            8503,
            {
                "step": "homeassistant",
                "action": "update",
                "key": "adapter.homeassistant.load_emr_entity_ids",
                "value": ["sensor.stored_manual_id"],
            },
        )
        supervisor.assert_called_once()
        assert state["entities"] == [
            {"id": "sensor.power", "kind": "power", "name": "Power"},
            {"id": "camera.garden", "kind": "state", "name": "camera.garden"},
        ]
        fields = {field["key"]: field for field in state["fields"]}
        assert fields["adapter.homeassistant.load_emr_entity_ids"]["value"] == [
            "sensor.stored_manual_id"
        ]
        assert fields["adapter.homeassistant.solution_entity_ids"]["options"] == [
            "sensor.eos_solution"
        ]


class TestSetupSuggestions:
    """Gather usable Home Assistant setup values without applying them."""

    def test_reads_energy_roles_and_registered_measurements(
        self, supervisor: Mock, websocket: Mock, config_eos: ConfigEOS
    ) -> None:
        """Accept real meter entities and group compatible measurements by registry device."""
        from fastapi.testclient import TestClient

        from akkudoktoreos.server.eos import app

        energy_attributes = {
            "unit_of_measurement": "kWh",
            "device_class": "energy",
            "state_class": "total_increasing",
        }
        meters = ["grid_in", "grid_out", "tariff", "pv", "home", "both", "eos_plan"]
        states = [
            {"entity_id": f"sensor.{name}", "state": "0", "attributes": energy_attributes}
            for name in meters
        ]
        states.extend(
            [
                {"entity_id": "sensor.signed", "state": "-10", "attributes": energy_attributes},
                {
                    "entity_id": "sensor.net",
                    "state": "10",
                    "attributes": {**energy_attributes, "state_class": "total"},
                },
                {
                    "entity_id": "sensor.watt_hours",
                    "state": "20",
                    "attributes": {**energy_attributes, "unit_of_measurement": "Wh"},
                },
                {
                    "entity_id": "sensor.storage_soc_factor",
                    "state": "0.6",
                    "attributes": {"friendly_name": "State of charge factor", "private": "hidden"},
                },
                {
                    "entity_id": "sensor.storage_soc_percent",
                    "state": "60",
                    "attributes": {"unit_of_measurement": "%", "device_class": "battery"},
                },
                {
                    "entity_id": "sensor.storage_temperature",
                    "state": "22",
                    "attributes": {"unit_of_measurement": "°C", "device_class": "temperature"},
                },
                {
                    "entity_id": "sensor.storage_power",
                    "state": "1000",
                    "attributes": {"unit_of_measurement": "W", "device_class": "power"},
                },
                {
                    "entity_id": "sensor.hidden_temperature",
                    "state": "23",
                    "attributes": {"unit_of_measurement": "°C", "device_class": "temperature"},
                },
            ]
        )
        supervisor.side_effect = [
            Mock(status_code=200, json=lambda: {"latitude": 0, "longitude": 8}),
            Mock(status_code=200, json=lambda: states),
        ]
        energy_sources = [
            {
                "type": "grid",
                "stat_energy_from": "sensor.grid_in",
                "stat_energy_to": "sensor.grid_out",
            },
            {
                "type": "grid",
                "flow_from": [{"stat_energy_from": "sensor.tariff"}],
                "flow_to": [{"stat_energy_to": "sensor.grid_out"}],
            },
            {"type": "grid", "stat_energy_from": "sensor.both", "stat_energy_to": "sensor.both"},
            {"type": "solar", "stat_energy_from": "sensor.pv"},
            {"type": "home", "stat_energy_to": "sensor.home"},
            *(
                {"type": "solar", "stat_energy_from": statistic}
                for statistic in (
                    "sensor.signed",
                    "sensor.net",
                    "sensor.watt_hours",
                    "sensor.eos_plan",
                    "integration:stat",
                )
            ),
        ]
        websocket.recv.side_effect = [
            json.dumps(message)
            for message in [
                {"type": "auth_required"},
                {"type": "auth_ok"},
                {
                    "id": 3,
                    "type": "result",
                    "success": True,
                    "result": [
                        {"entity_id": "sensor.storage_soc_factor", "device_id": "device"},
                        {"entity_id": "sensor.storage_soc_percent", "device_id": "device"},
                        {"entity_id": "sensor.storage_temperature", "device_id": "device"},
                        {"entity_id": "sensor.storage_power", "device_id": "device"},
                        {
                            "entity_id": "sensor.hidden_temperature",
                            "device_id": "device",
                            "hidden_by": "user",
                        },
                    ],
                },
                {
                    "id": 2,
                    "type": "result",
                    "success": True,
                    "result": [
                        {"id": "device", "name": "Factory name", "name_by_user": "Home battery"},
                        {"id": "offline", "name": "HOME-BATTERY"},
                        {"id": "unrelated", "name": "Other device"},
                    ],
                },
                {
                    "id": 1,
                    "type": "result",
                    "success": True,
                    "result": {"energy_sources": energy_sources},
                },
            ]
        ]
        old_latitude = config_eos.general.latitude
        response = TestClient(app).get("/v1/adapter/homeassistant/setup/suggestions")
        assert response.status_code == 200
        assert response.headers["Cache-Control"] == "no-store"
        assert response.json() == {
            "available": True,
            "coordinates": {"latitude": 0.0, "longitude": 8.0},
            "meters": {
                "grid_import": ["sensor.grid_in", "sensor.tariff"],
                "grid_export": ["sensor.grid_out"],
                "pv_production": ["sensor.pv"],
                "load": ["sensor.home"],
            },
            "devices": [
                {
                    "name": "Home battery",
                    "entities": [
                        {
                            "id": "sensor.storage_soc_factor",
                            "name": "State of charge factor",
                            "kind": "soc",
                        },
                        {
                            "id": "sensor.storage_temperature",
                            "name": "sensor.storage_temperature",
                            "kind": "temperature",
                        },
                    ],
                },
                {"name": "HOME-BATTERY", "entities": []},
            ],
        }
        assert config_eos.general.latitude == old_latitude
        assert [call.args[0] for call in supervisor.call_args_list] == [
            "http://supervisor/core/api/config",
            "http://supervisor/core/api/states",
        ]
        assert [json.loads(call.args[0]) for call in websocket.send.call_args_list] == [
            {"type": "auth", "access_token": "test-token"},
            {"id": 1, "type": "energy/get_prefs"},
            {"id": 2, "type": "config/device_registry/list"},
            {"id": 3, "type": "config/entity_registry/list"},
        ]

    def test_keeps_successful_reads_when_later_requests_fail(
        self, supervisor: Mock, websocket: Mock
    ) -> None:
        """Retain an earlier confirmed meter even if another capability is unavailable."""
        states = [
            {
                "entity_id": "sensor.grid_in",
                "state": "1",
                "attributes": {"unit_of_measurement": "kWh", "state_class": "total_increasing"},
            }
        ]
        supervisor.side_effect = [requests.Timeout(), Mock(status_code=200, json=lambda: states)]
        websocket.recv.side_effect = [
            '{"type": "auth_required"}',
            '{"type": "auth_ok"}',
            json.dumps(
                {
                    "id": 1,
                    "type": "result",
                    "success": True,
                    "result": {
                        "energy_sources": [{"type": "grid", "stat_energy_from": "sensor.grid_in"}]
                    },
                }
            ),
            '{"id": 3, "type": "result", "success": false}',
            TimeoutError(),
        ]
        assert setuphomeassistant.setup_suggestions() == {
            "available": True,
            "coordinates": None,
            "meters": {"grid_import": ["sensor.grid_in"]},
            "devices": [],
        }

    def test_malformed_capabilities_leave_the_coordinates_available(
        self, supervisor: Mock, websocket: Mock
    ) -> None:
        """Keep the location when the states endpoint returns a non-array payload."""
        supervisor.side_effect = [
            Mock(status_code=200, json=lambda: {"latitude": 1, "longitude": 2}),
            Mock(status_code=200, json=lambda: {"states": "invalid"}),
        ]
        assert setuphomeassistant.setup_suggestions() == {
            "available": True,
            "coordinates": {"latitude": 1.0, "longitude": 2.0},
            "meters": {},
            "devices": [],
        }
        websocket.recv.assert_not_called()

    def test_standalone_eos_has_no_suggestions(
        self, supervisor: Mock, websocket: Mock, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Avoid Supervisor calls when EOS runs without Home Assistant."""
        monkeypatch.delenv("SUPERVISOR_TOKEN")
        assert setuphomeassistant.setup_suggestions() == {
            "available": False,
            "coordinates": None,
            "meters": {},
            "devices": [],
        }
        supervisor.assert_not_called()
        websocket.recv.assert_not_called()


class TestDiscoverSetupHomeAssistantDevices:
    """Discover registered HA devices with enabled, visible sensors across vendors."""

    def test_inventory_requires_registered_sensor_but_keeps_offline_sensors(
        self, supervisor: Mock, websocket: Mock
    ) -> None:
        """Keep textual and unavailable sensors and exclude devices without visible sensors."""
        devices = [
            {
                "id": "meter",
                "name": "Factory meter",
                "name_by_user": "Zähler",
                "manufacturer": "Shelly",
                "model": "3EM",
                "configuration_url": "private-device-url",
            },
            {"id": "disabled", "name": "Disabled", "disabled_by": "user"},
            {"id": "custom", "name": "", "manufacturer": "", "model": "EV Charger"},
            {"id": "camera", "name": "Camera", "manufacturer": "Other"},
            {"id": "switch", "name": "Switch"},
        ]
        entries = [
            {"entity_id": "sensor.meter_energy", "device_id": "meter"},
            {"entity_id": "sensor.meter_power", "device_id": "meter"},
            {"entity_id": "sensor.hidden", "device_id": "switch", "hidden_by": "user"},
            {"entity_id": "sensor.disabled", "device_id": "switch", "disabled_by": "user"},
            {"entity_id": "sensor.disabled_device", "device_id": "disabled"},
            {
                "entity_id": "sensor.offline",
                "device_id": "meter",
                "name": " Custom power ",
                "original_name": "Default power",
            },
            {"entity_id": "sensor.mode", "device_id": "meter"},
            {"entity_id": "sensor.invalid_power", "device_id": "meter"},
            {"entity_id": "sensor.invalid_temperature", "device_id": "meter"},
            {
                "entity_id": "binary_sensor.vehicle_connected",
                "device_id": "custom",
                "original_name": "Vehicle connected",
            },
            {"entity_id": "sensor.ambiguous", "device_id": "meter"},
            {"entity_id": "sensor.ambiguous", "device_id": "camera"},
            {"entity_id": "camera.front_door", "device_id": "camera"},
            {"entity_id": "switch.socket", "device_id": "switch"},
        ]
        power = {"device_class": "power", "unit_of_measurement": "W"}
        states = [
            {
                "entity_id": "sensor.meter_energy",
                "state": "0",
                "attributes": {"unit_of_measurement": "kWh", "state_class": "total_increasing"},
            },
            {
                "entity_id": "sensor.meter_power",
                "state": "-25",
                "attributes": {**power, "friendly_name": "Power", "private": "private-attribute"},
            },
            {"entity_id": "sensor.mode", "state": "ready", "attributes": {"friendly_name": "Mode"}},
            {"entity_id": "sensor.invalid_power", "state": "NaN", "attributes": power},
            {
                "entity_id": "sensor.invalid_temperature",
                "state": "error",
                "attributes": {"device_class": "temperature", "unit_of_measurement": "°C"},
            },
            *(
                {
                    "entity_id": f"sensor.{name}",
                    "state": "unavailable" if name == "offline" else "20",
                    "attributes": power,
                }
                for name in ("hidden", "disabled", "offline", "ambiguous", "unregistered")
            ),
        ]
        supervisor.return_value.json.return_value = states
        websocket.recv.side_effect = [
            '{"type": "auth_required"}',
            '{"type": "auth_ok"}',
            json.dumps({"id": 2, "type": "result", "success": True, "result": entries}),
            json.dumps({"id": 1, "type": "result", "success": True, "result": devices}),
        ]

        inventory = setuphomeassistant.discover_setup_homeassistant_devices()

        assert inventory == [
            {
                "id": "homeassistant:custom",
                "name": "EV Charger",
                "manufacturer": None,
                "model": "EV Charger",
                "source": "homeassistant",
                "host": None,
                "entities": [
                    {
                        "id": "binary_sensor.vehicle_connected",
                        "name": "Vehicle connected",
                        "kind": "boolean",
                    },
                ],
            },
            {
                "id": "homeassistant:meter",
                "name": "Zähler",
                "manufacturer": "Shelly",
                "model": "3EM",
                "source": "homeassistant",
                "host": None,
                "entities": [
                    {"id": "sensor.invalid_power", "name": "sensor.invalid_power", "kind": "state"},
                    {
                        "id": "sensor.invalid_temperature",
                        "name": "sensor.invalid_temperature",
                        "kind": "state",
                    },
                    {"id": "sensor.meter_energy", "name": "sensor.meter_energy", "kind": "energy"},
                    {"id": "sensor.meter_power", "name": "Power", "kind": "power"},
                    {"id": "sensor.mode", "name": "Mode", "kind": "state"},
                    {"id": "sensor.offline", "name": "Custom power", "kind": "power"},
                ],
            },
        ]
        assert [json.loads(call.args[0])["type"] for call in websocket.send.call_args_list] == [
            "auth",
            "config/device_registry/list",
            "config/entity_registry/list",
        ]
        assert [call.args[0] for call in supervisor.call_args_list] == [
            "http://supervisor/core/api/states"
        ]

    def test_unavailable_states_leave_inventory_devices_intact(
        self, supervisor: Mock, websocket: Mock
    ) -> None:
        """Keep registry identities when Home Assistant cannot supply live states."""
        supervisor.side_effect = requests.Timeout()
        websocket.recv.side_effect = [
            '{"type": "auth_required"}',
            '{"type": "auth_ok"}',
            '{"id": 1, "type": "result", "success": true, "result": [{"id": "charger"}]}',
            '{"id": 2, "type": "result", "success": true, "result": '
            '[{"entity_id": "sensor.charger", "device_id": "charger"}]}',
        ]
        result = setuphomeassistant.discover_setup_homeassistant_devices()
        assert [device["id"] for device in result] == ["homeassistant:charger"]
        assert result[0]["entities"] == [
            {"id": "sensor.charger", "name": "sensor.charger", "kind": "state"},
        ]

    def test_unavailable_registry_cannot_supply_devices(
        self, supervisor: Mock, websocket: Mock
    ) -> None:
        """Require verified entity associations even when the device registry succeeded."""
        websocket.recv.side_effect = [
            '{"type": "auth_required"}',
            '{"type": "auth_ok"}',
            '{"id": 1, "type": "result", "success": true, "result": [{"id": "charger"}]}',
            '{"id": 2, "type": "result", "success": false}',
        ]

        assert setuphomeassistant.discover_setup_homeassistant_devices() == []
        supervisor.assert_not_called()

    def test_standalone_eos_has_no_home_assistant_devices(
        self, supervisor: Mock, websocket: Mock, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Avoid Supervisor calls when Home Assistant is not connected."""
        monkeypatch.delenv("SUPERVISOR_TOKEN")
        assert setuphomeassistant.discover_setup_homeassistant_devices() == []
        supervisor.assert_not_called()
        websocket.recv.assert_not_called()
