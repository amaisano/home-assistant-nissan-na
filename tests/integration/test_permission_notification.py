"""The re-authorization notification covers only signals an enabled entity needs.

Before 0.21.9.6 any PERMISSION error raised it on every restart, e.g. for the
cabin HVAC signals no entity reads. Deselecting a signal in the Smartcar
Dashboard doesn't remove its stored PERMISSION result, so it never cleared.
"""

import copy

import httpx
import pytest
import respx
from homeassistant.components import persistent_notification as pn
from homeassistant.helpers import entity_registry as er
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.nissan_na.const import DOMAIN

from .test_flow import API_CLIENT_ID, USER, VEH, VIN, V3, _conn, _mock_connections, _mock_token, _mock_vin
from .test_webhook import LIVE_SNAPSHOT, MGMT

NOTIF = f"nissan_na_permission_{VEH}"
HVAC = ["hvac-iscabinhvacactive", "hvac-cabintargettemperature"]
USER_DISABLED = er.RegistryEntryDisabler.USER


def _refused(code):
    return {"id": code, "type": "signal", "attributes": {"code": code, "body": {"value": False}, "status": {
        "value": "ERROR", "error": {"type": "PERMISSION", "code": "UNKNOWN", "resolution": {"type": "REAUTHENTICATE"}}}}}


async def _setup(hass, refused, registered=()):
    entry = MockConfigEntry(
        domain=DOMAIN, unique_id=USER,
        data={"client_id": API_CLIENT_ID, "client_secret": "s", "user_id": USER, "management_token": MGMT},
    )
    entry.add_to_hass(hass)
    for platform, key, disabled_by in registered:
        er.async_get(hass).async_get_or_create(
            platform, DOMAIN, f"{VIN}_{key}", config_entry=entry, disabled_by=disabled_by)
    snap = copy.deepcopy(LIVE_SNAPSHOT)
    snap["data"] = [  # the live snapshot has a refused signal of its own
        s for s in snap["data"]
        if s["attributes"]["code"] not in refused and "PERMISSION" not in str(s["attributes"].get("status"))]
    snap["data"] += [_refused(c) for c in refused]
    _mock_token()
    _mock_connections([_conn()])
    _mock_vin()
    respx.get(f"{V3}/vehicles/{VEH}/signals").mock(return_value=httpx.Response(200, json=snap))
    respx.route(host="vehicle.api.smartcar.com").mock(return_value=httpx.Response(404, json={"errors": []}))
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    return pn._async_get_or_create_notifications(hass).get(NOTIF)


@respx.mock
async def test_unused_signals_are_quiet_and_clear_a_stale_notification(hass, caplog):
    pn.async_create(hass, "old", notification_id=NOTIF)
    assert await _setup(hass, HVAC) is None
    assert not [r for r in caplog.records if r.levelname == "WARNING" and "hvac-" in r.getMessage()]


@pytest.mark.parametrize(("code", "platform", "key"), [
    ("odometer-traveleddistance", "sensor", "odometer.distance"),
    ("wheel-tires", "sensor", "tires.backLeft.pressure"),
    ("closure-doors", "binary_sensor", "closure.doors.frontLeft.isOpen"),
    ("closure-islocked", "lock", "door_lock"),
    ("location-preciselocation", "device_tracker", "location"),
    ("charge-chargelimits", "number", "charge_limit"),
])
@respx.mock
async def test_signal_of_an_enabled_entity_notifies(hass, code, platform, key):
    notif = await _setup(hass, [*HVAC, code], [(platform, key, None)])
    assert code in notif["message"]
    assert "**1 signal(s)" in notif["message"] and "hvac-" not in notif["message"]


@respx.mock
async def test_first_setup_counts_sensors_not_registered_yet(hass):
    notif = await _setup(hass, ["odometer-traveleddistance"])
    assert "odometer-traveleddistance" in notif["message"]


@respx.mock
async def test_signal_whose_entities_are_all_disabled_is_quiet(hass):
    fuel = ["internalcombustionengine-fuellevel", "internalcombustionengine-range"]
    assert await _setup(hass, fuel, [
        ("sensor", "fuel.percentRemaining", USER_DISABLED), ("sensor", "fuel.range", USER_DISABLED)]) is None


@respx.mock
async def test_one_enabled_entity_is_enough(hass):
    # Same key on two platforms: the sensor twin is disabled, the binary sensor isn't
    notif = await _setup(hass, ["charge-ischargingcableconnected"], [
        ("sensor", "charge.isPluggedIn", USER_DISABLED), ("binary_sensor", "charge.isPluggedIn", None)])
    assert "charge-ischargingcableconnected" in notif["message"]
