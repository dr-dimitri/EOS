"""Read device identities and matching profiles for the guided setup."""

from collections import defaultdict
from typing import Literal

from fastapi import APIRouter, Request, Response
from pydantic import BaseModel, StrictBool
from typing_extensions import TypedDict

from akkudoktoreos.adapter.setuphomeassistant import (
    DiscoveredSetupDevice,
    discover_setup_homeassistant_devices,
)
from akkudoktoreos.adapter.setupnetwork import discover_setup_network_devices
from akkudoktoreos.devices.profile.batteryprofile import BatteryProfileSettings
from akkudoktoreos.devices.profile.inverterprofile import InverterProfileSettings
from akkudoktoreos.devices.profile.profilestore import get_profile_store
from akkudoktoreos.server.rest.error import EOSProblem

router = APIRouter(prefix="/v1/adapter/setup", tags=["adapter"])


class SetupProfileMatch(TypedDict):
    """An EOS profile that names the reported device model."""

    kind: Literal["battery", "inverter"]
    name: str


class SetupDeviceCandidate(DiscoveredSetupDevice):
    """A discovered device and its matching EOS profiles."""

    profiles: list[SetupProfileMatch]


class SetupNetworkSearch(BaseModel):
    """An explicit request to inspect local devices."""

    host: str | None = None
    include_network: StrictBool = False


def _profiles_by_model() -> dict[str, list[SetupProfileMatch]]:
    """Index valid profiles by their declared device model."""
    store = get_profile_store()
    profiles: dict[str, list[SetupProfileMatch]] = defaultdict(list)
    for entry in store.list_profiles(BatteryProfileSettings):
        try:
            battery = store.load(BatteryProfileSettings, entry.name)
        except (OSError, ValueError):
            continue
        profiles[battery.battery_model.strip().casefold()].append(
            {"kind": "battery", "name": entry.name}
        )
    for entry in store.list_profiles(InverterProfileSettings):
        try:
            inverter = store.load(InverterProfileSettings, entry.name)
        except (OSError, ValueError):
            continue
        profiles[inverter.inverter_model.strip().casefold()].append(
            {"kind": "inverter", "name": entry.name}
        )
    return profiles


def _describe_devices(inventory: list[DiscoveredSetupDevice]) -> list[SetupDeviceCandidate]:
    """List each discovered device once, with its matching EOS profiles."""
    devices = {device["id"]: device for device in inventory}
    profiles = _profiles_by_model() if any(device["model"] for device in devices.values()) else {}
    results: list[SetupDeviceCandidate] = []
    for device in sorted(devices.values(), key=lambda item: (item["name"].casefold(), item["id"])):
        matches: list[SetupProfileMatch] = []
        model = device["model"]
        if model:
            manufacturer = device["manufacturer"]
            full_model = f"{manufacturer} {model}" if manufacturer else model
            names = dict.fromkeys(name.strip().casefold() for name in (full_model, model))
            for name in names:
                if name:
                    matches.extend(profiles.get(name, []))
        results.append({**device, "profiles": matches})
    return results


@router.get("/devices")
def get_setup_devices(response: Response) -> list[SetupDeviceCandidate]:
    """List registered Home Assistant devices and their matching EOS profiles."""
    response.headers["Cache-Control"] = "no-store"
    return _describe_devices(discover_setup_homeassistant_devices())


@router.post("/devices")
def post_setup_devices(
    request: Request, response: Response, search: SetupNetworkSearch
) -> list[SetupDeviceCandidate]:
    """Search local announcements or check a single private IPv4 address."""
    if request.headers.get("content-type", "").partition(";")[0] != "application/json":
        raise EOSProblem(status=415, title="Unsupported media type", detail="Use application/json.")
    try:
        network = (
            discover_setup_network_devices(search.host)
            if search.host is not None or search.include_network
            else []
        )
    except ValueError as exc:
        raise EOSProblem(
            status=422, title="Invalid device address", detail="Enter a private IPv4 address."
        ) from exc
    home_assistant = discover_setup_homeassistant_devices() if search.host is None else []
    response.headers["Cache-Control"] = "no-store"
    return _describe_devices(home_assistant + network)
