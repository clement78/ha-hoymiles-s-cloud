# custom_components/hoymiles_nimbus/binary_sensor.py

import logging
from homeassistant.components.binary_sensor import BinarySensorEntity, BinarySensorDeviceClass

from .hoymiles_client import HoymilesClient
from .device_registry import create_station_device_info

DOMAIN = "hoymiles_nimbus"

_LOGGER = logging.getLogger(__name__)


async def async_setup_entry(hass, config_entry, async_add_entities):
    """Set up Hoymiles binary sensors."""
    client = hass.data[DOMAIN][config_entry.entry_id]

    await hass.async_add_executor_job(client.login)

    _LOGGER.debug("Fetching station data for binary sensors...")
    stations = await hass.async_add_executor_job(client.get_all_stations)

    entities = []

    for station in stations:
        station_name = station.get('name', 'Unknown')
        customer_name = station.get('_customer_name')
        sid = station.get("id")
        device_info = create_station_device_info(sid, station_name, customer_name)

        display_name = f"[{customer_name}] {station_name}" if customer_name else station_name

        # DTU connectivity sensor (always created)
        entities.append(HoymilesStationOnlineSensor(client, display_name, sid, device_info))

        # Battery presence sensor (only created when battery hardware detected)
        has_battery = await hass.async_add_executor_job(client.station_has_battery, sid)
        if has_battery:
            entities.append(HoymilesStationBatteryOnlineSensor(client, display_name, sid, device_info))

    _LOGGER.debug(f"Created {len(entities)} binary sensor(s) for Hoymiles stations")
    async_add_entities(entities)


class HoymilesStationOnlineSensor(BinarySensorEntity):
    """Binary sensor: all DTUs in a station are online."""

    def __init__(self, client, station_name, sid, device_info):
        self._client = client
        self._sid = sid
        self._attr_name = f"{station_name} Fully Online"
        self._attr_unique_id = f"hoymiles_nimbus_{sid}_fully_online"
        self._attr_device_class = BinarySensorDeviceClass.CONNECTIVITY
        self._attr_device_info = device_info
        self._attr_icon = "mdi:lan-connect"
        self._state = None
        self._dtu_count = 0

    @property
    def is_on(self):
        """Return true if all DTUs are online."""
        return self._state

    @property
    def extra_state_attributes(self):
        return {"dtu_count": self._dtu_count}

    async def async_update(self):
        """Fetch DTU connection status."""
        try:
            tree_data = await self.hass.async_add_executor_job(
                self._client.select_device_of_tree, self._sid
            )
            dtus = self._client.parse_dtu_info(tree_data)
            self._dtu_count = len(dtus)

            if not dtus:
                self._state = False
                _LOGGER.debug(f"Station {self._sid}: No DTUs found")
            else:
                self._state = all(dtu.get('connect', False) for dtu in dtus)
                online_count = sum(1 for dtu in dtus if dtu.get('connect', False))
                _LOGGER.debug(
                    "Station %s: %d/%d DTUs online. Fully online: %s",
                    self._sid, online_count, len(dtus), self._state
                )
        except Exception as e:
            _LOGGER.warning("Failed to update DTU status for station %s: %s", self._sid, e)
            self._state = None


class HoymilesStationBatteryOnlineSensor(BinarySensorEntity):
    """Binary sensor: battery/ESS device is online and communicating."""

    def __init__(self, client, station_name, sid, device_info):
        self._client = client
        self._sid = sid
        self._attr_name = f"{station_name} Battery Online"
        self._attr_unique_id = f"hoymiles_nimbus_{sid}_battery_online"
        self._attr_device_class = BinarySensorDeviceClass.CONNECTIVITY
        self._attr_device_info = device_info
        self._attr_icon = "mdi:battery-check"
        self._state = None
        self._battery_count = 0

    @property
    def is_on(self):
        """Return true if all battery devices are online."""
        return self._state

    @property
    def extra_state_attributes(self):
        return {"battery_device_count": self._battery_count}

    async def async_update(self):
        """Check battery device connectivity."""
        try:
            batteries = await self.hass.async_add_executor_job(
                self._client.get_battery_devices, self._sid
            )
            self._battery_count = len(batteries)

            if not batteries:
                self._state = False
            else:
                # Battery devices use 'connect' or 'online' field (try both)
                def is_online(b):
                    return (
                        b.get('connect', False) or
                        b.get('online', False) or
                        b.get('warn_data', {}).get('connect', False)
                    )
                self._state = all(is_online(b) for b in batteries)
                online_count = sum(1 for b in batteries if is_online(b))
                _LOGGER.debug(
                    "Station %s: %d/%d battery device(s) online",
                    self._sid, online_count, len(batteries)
                )
        except Exception as e:
            _LOGGER.warning("Failed to update battery status for station %s: %s", self._sid, e)
            self._state = None
