# custom_components/hoymiles_cloud/sensor.py

import logging
from homeassistant.components.sensor import SensorEntity, SensorStateClass
from homeassistant.const import (
    UnitOfPower,
    UnitOfEnergy,
    UnitOfElectricPotential,
    UnitOfElectricCurrent,
    PERCENTAGE,
)

from .hoymiles_client import HoymilesClient
from .device_registry import create_station_device_info, create_module_device_info

DOMAIN = "hoymiles_nimbus"

_LOGGER = logging.getLogger(__name__)


class HoymilesSystemCoordinator:
    """Coordinator to manage system data updates for all module sensors."""

    def __init__(self, hass, client, initial_system):
        self._hass = hass
        self._client = client
        self._system = initial_system
        self._last_update = None

    async def get_system(self):
        """Get the current system data, updating if needed."""
        import datetime
        now = datetime.datetime.now()

        if (self._last_update is None or
                (now - self._last_update).total_seconds() > 30):

            self._system = await self._hass.async_add_executor_job(self._client.map_system_all)
            await self._hass.async_add_executor_job(self._client.fill_system_data, self._system)
            self._last_update = now

        return self._system

    def find_module(self, station_id, module_id):
        """Find a specific module in the system."""
        for station in self._system:
            if station.station_id == station_id:
                for microinverter in station.microinverters:
                    for module in microinverter.modules:
                        if module.id == module_id:
                            return module
        return None


def _pick(data, *keys, default=None):
    """Return the first non-None value found among the given keys in data."""
    for k in keys:
        v = data.get(k)
        if v is not None:
            return v
    return default


async def async_setup_entry(hass, config_entry, async_add_entities):
    client = hass.data[DOMAIN][config_entry.entry_id]

    await hass.async_add_executor_job(client.login)

    _LOGGER.warning("Fetching device data from Hoymiles S-Cloud...")
    stations = await hass.async_add_executor_job(client.get_all_stations)

    system = await hass.async_add_executor_job(client.map_system_all)
    await hass.async_add_executor_job(client.fill_system_data, system)

    _LOGGER.warning("Found %d station(s) in Hoymiles account", len(stations))

    entities = []
    system_coordinator = HoymilesSystemCoordinator(hass, client, system)

    for station in stations:
        station_name = station.get('name', 'Unknown')
        customer_name = station.get('_customer_name')
        sid = station.get("id")
        device_info = create_station_device_info(sid, station_name, customer_name)
        name = device_info["name"]

        # Core power / energy sensors (always present)
        entities.append(HoymilesStationPowerSensor(client, name, sid, device_info))
        entities.append(HoymilesStationEnergySensor(client, name, sid, device_info))
        entities.append(HoymilesStationTotalEnergySensor(client, name, sid, device_info))
        entities.append(HoymilesStationRatioSensor(client, name, sid, device_info))

        # Grid / load sensors (shown for all stations; unavailable if API doesn't return the field)
        entities.append(HoymilesStationGridPowerSensor(client, name, sid, device_info))
        entities.append(HoymilesStationLoadPowerSensor(client, name, sid, device_info))

        # Operation mode (shown for all stations)
        entities.append(HoymilesStationOperationModeSensor(client, name, sid, device_info))

        # Battery sensors — only created when a battery device is detected
        has_battery = await hass.async_add_executor_job(client.station_has_battery, sid)
        if has_battery:
            _LOGGER.warning("Station %s (%s): battery detected, creating battery sensors", sid, station_name)
            entities.append(HoymilesStationBatterySocSensor(client, name, sid, device_info))
            entities.append(HoymilesStationBatteryPowerSensor(client, name, sid, device_info))
            entities.append(HoymilesStationBatteryModeSensor(client, name, sid, device_info))

    # Individual solar module sensors
    for station in system:
        station_name = station.name
        customer_name = station.customer_name
        sid = station.station_id
        station_identifier = f"hoymiles_station_{station.station_id}"

        for microinverter in station.microinverters:
            for module in microinverter.modules:
                if customer_name:
                    module_name = f"[{customer_name}] {station_name} Panel {module.id}"
                else:
                    module_name = f"{station_name} Panel {module.id}"

                module_device_info = create_module_device_info(module.id, station_identifier)

                entities.append(HoymilesSolarModulePowerSensor(system_coordinator, module_name, station.station_id, module, module_device_info))
                entities.append(HoymilesSolarModuleVoltageSensor(system_coordinator, module_name, station.station_id, module, module_device_info))
                entities.append(HoymilesSolarModuleCurrentSensor(system_coordinator, module_name, station.station_id, module, module_device_info))

    _LOGGER.warning("Created %d sensors for Hoymiles devices", len(entities))
    async_add_entities(entities)


# =============================================================================
# STATION-LEVEL SENSORS
# =============================================================================

class HoymilesStationPowerSensor(SensorEntity):
    def __init__(self, client, name, sid, device_info):
        self._client = client
        self._sid = sid
        self._attr_name = f"{name} Current Power"
        self._attr_native_unit_of_measurement = UnitOfPower.WATT
        self._attr_unique_id = f"hoymiles_nimbus_{sid}_power"
        self._attr_device_class = "power"
        self._attr_device_info = device_info
        self._attr_state_class = SensorStateClass.MEASUREMENT
        self._state = None

    @property
    def native_value(self):
        return self._state

    async def async_update(self):
        data = await self.hass.async_add_executor_job(self._client.get_station_realtime_data, self._sid)
        val = _pick(data, "real_power", "pv_power")
        self._state = float(val) if val is not None else None


class HoymilesStationEnergySensor(SensorEntity):
    def __init__(self, client, name, sid, device_info):
        self._client = client
        self._sid = sid
        self._attr_name = f"{name} Daily Energy"
        self._attr_native_unit_of_measurement = UnitOfEnergy.KILO_WATT_HOUR
        self._attr_unique_id = f"hoymiles_nimbus_{sid}_energy"
        self._attr_device_class = "energy"
        self._attr_state_class = "total_increasing"
        self._attr_icon = "mdi:solar-power"
        self._attr_device_info = device_info
        self._state = None

    @property
    def native_value(self):
        return self._state

    async def async_update(self):
        data = await self.hass.async_add_executor_job(self._client.get_station_realtime_data, self._sid)
        val = _pick(data, "today_eq")
        self._state = round(float(val) / 1000, 3) if val is not None else None


class HoymilesStationTotalEnergySensor(SensorEntity):
    """Cumulative total energy sensor from lifetime production."""

    def __init__(self, client, name, sid, device_info):
        self._client = client
        self._sid = sid
        self._attr_name = f"{name} Total Energy"
        self._attr_native_unit_of_measurement = UnitOfEnergy.KILO_WATT_HOUR
        self._attr_unique_id = f"hoymiles_nimbus_{sid}_total_energy"
        self._attr_device_class = "energy"
        self._attr_state_class = SensorStateClass.TOTAL_INCREASING
        self._attr_icon = "mdi:solar-power"
        self._attr_device_info = device_info
        self._state = None

    @property
    def native_value(self):
        return self._state

    async def async_update(self):
        data = await self.hass.async_add_executor_job(self._client.get_station_realtime_data, self._sid)
        val = _pick(data, "total_eq")
        self._state = round(float(val) / 1000, 3) if val is not None else None


class HoymilesStationRatioSensor(SensorEntity):
    def __init__(self, client, name, sid, device_info):
        self._client = client
        self._sid = sid
        self._attr_name = f"{name} Performance Ratio"
        self._attr_native_unit_of_measurement = PERCENTAGE
        self._attr_unique_id = f"hoymiles_nimbus_{sid}_performance_ratio"
        self._attr_state_class = "measurement"
        self._attr_icon = "mdi:percent"
        self._attr_device_info = device_info
        self._state = None

    @property
    def native_value(self):
        return self._state

    async def async_update(self):
        data = await self.hass.async_add_executor_job(self._client.get_station_realtime_data, self._sid)
        capacity = _pick(data, "capacitor")
        current_power = _pick(data, "real_power", "pv_power")
        if capacity and current_power and float(capacity) > 0:
            self._state = round((float(current_power) / (float(capacity) * 1000)) * 100, 2)
        else:
            self._state = 0


class HoymilesStationGridPowerSensor(SensorEntity):
    """Grid import/export power. Positive = importing from grid, negative = exporting."""

    def __init__(self, client, name, sid, device_info):
        self._client = client
        self._sid = sid
        self._attr_name = f"{name} Grid Power"
        self._attr_native_unit_of_measurement = UnitOfPower.WATT
        self._attr_unique_id = f"hoymiles_nimbus_{sid}_grid_power"
        self._attr_device_class = "power"
        self._attr_state_class = SensorStateClass.MEASUREMENT
        self._attr_icon = "mdi:transmission-tower"
        self._attr_device_info = device_info
        self._state = None

    @property
    def native_value(self):
        return self._state

    async def async_update(self):
        data = await self.hass.async_add_executor_job(self._client.get_station_realtime_data, self._sid)
        val = _pick(data, "on_grid_power", "grid_power", "grid")
        self._state = float(val) if val is not None else None


class HoymilesStationLoadPowerSensor(SensorEntity):
    """Home/site consumption power."""

    def __init__(self, client, name, sid, device_info):
        self._client = client
        self._sid = sid
        self._attr_name = f"{name} Load Power"
        self._attr_native_unit_of_measurement = UnitOfPower.WATT
        self._attr_unique_id = f"hoymiles_nimbus_{sid}_load_power"
        self._attr_device_class = "power"
        self._attr_state_class = SensorStateClass.MEASUREMENT
        self._attr_icon = "mdi:home-lightning-bolt"
        self._attr_device_info = device_info
        self._state = None

    @property
    def native_value(self):
        return self._state

    async def async_update(self):
        data = await self.hass.async_add_executor_job(self._client.get_station_realtime_data, self._sid)
        val = _pick(data, "load", "load_power", "consumption")
        self._state = float(val) if val is not None else None


class HoymilesStationOperationModeSensor(SensorEntity):
    """Station operation mode: Self-Consumption, Feed-in Priority, Backup, etc."""

    def __init__(self, client, name, sid, device_info):
        self._client = client
        self._sid = sid
        self._attr_name = f"{name} Operation Mode"
        self._attr_unique_id = f"hoymiles_nimbus_{sid}_operation_mode"
        self._attr_icon = "mdi:tune"
        self._attr_device_info = device_info
        self._state = None

    @property
    def native_value(self):
        return self._state

    async def async_update(self):
        mode_int = await self.hass.async_add_executor_job(
            self._client.get_station_work_mode, self._sid
        )
        if mode_int is None:
            # Also check realtime data for inline mode field
            data = await self.hass.async_add_executor_job(
                self._client.get_station_realtime_data, self._sid
            )
            raw = _pick(data, "work_mode", "operation_mode", "mode")
            if raw is not None:
                mode_int = int(raw)

        if mode_int is not None:
            self._state = HoymilesClient.OPERATION_MODE_MAP.get(mode_int, f"Mode {mode_int}")
        else:
            self._state = None


# =============================================================================
# BATTERY SENSORS (created only for stations with detected battery hardware)
# =============================================================================

class HoymilesStationBatterySocSensor(SensorEntity):
    """Battery state of charge (%)."""

    def __init__(self, client, name, sid, device_info):
        self._client = client
        self._sid = sid
        self._attr_name = f"{name} Battery SOC"
        self._attr_native_unit_of_measurement = PERCENTAGE
        self._attr_unique_id = f"hoymiles_nimbus_{sid}_battery_soc"
        self._attr_device_class = "battery"
        self._attr_state_class = SensorStateClass.MEASUREMENT
        self._attr_icon = "mdi:battery"
        self._attr_device_info = device_info
        self._state = None

    @property
    def native_value(self):
        return self._state

    async def async_update(self):
        data = await self.hass.async_add_executor_job(self._client.get_station_realtime_data, self._sid)
        val = _pick(data, "battery_soc", "soc", "bat_soc")
        self._state = float(val) if val is not None else None


class HoymilesStationBatteryPowerSensor(SensorEntity):
    """Battery charge/discharge power. Positive = charging, negative = discharging."""

    def __init__(self, client, name, sid, device_info):
        self._client = client
        self._sid = sid
        self._attr_name = f"{name} Battery Power"
        self._attr_native_unit_of_measurement = UnitOfPower.WATT
        self._attr_unique_id = f"hoymiles_nimbus_{sid}_battery_power"
        self._attr_device_class = "power"
        self._attr_state_class = SensorStateClass.MEASUREMENT
        self._attr_icon = "mdi:battery-charging"
        self._attr_device_info = device_info
        self._state = None

    @property
    def native_value(self):
        return self._state

    async def async_update(self):
        data = await self.hass.async_add_executor_job(self._client.get_station_realtime_data, self._sid)
        val = _pick(data, "battery_power", "bat_power", "ess_power")
        self._state = float(val) if val is not None else None


class HoymilesStationBatteryModeSensor(SensorEntity):
    """Battery operating mode: Standby, Charging, Discharging, Fault, Offline."""

    def __init__(self, client, name, sid, device_info):
        self._client = client
        self._sid = sid
        self._attr_name = f"{name} Battery Mode"
        self._attr_unique_id = f"hoymiles_nimbus_{sid}_battery_mode"
        self._attr_icon = "mdi:battery-sync"
        self._attr_device_info = device_info
        self._state = None

    @property
    def native_value(self):
        return self._state

    async def async_update(self):
        data = await self.hass.async_add_executor_job(self._client.get_station_realtime_data, self._sid)
        raw = _pick(data, "battery_mode", "bat_mode", "ess_mode", "battery_status")
        if raw is not None:
            try:
                self._state = HoymilesClient.BATTERY_MODE_MAP.get(int(raw), f"Mode {raw}")
            except (ValueError, TypeError):
                # Some APIs return string labels directly
                self._state = str(raw)
        else:
            self._state = None


# =============================================================================
# MODULE-LEVEL SENSORS
# =============================================================================

class HoymilesSolarModulePowerSensor(SensorEntity):
    def __init__(self, coordinator, name, station_id, module, device_info):
        self._coordinator = coordinator
        self._station_id = station_id
        self._module_id = module.id
        self._attr_name = f"{name} Power"
        self._attr_native_unit_of_measurement = UnitOfPower.WATT
        self._attr_unique_id = f"hoymiles_nimbus_module_{module.id}_power"
        self._attr_device_class = "power"
        self._attr_state_class = "measurement"
        self._attr_device_info = device_info
        self._attr_icon = "mdi:solar-panel"
        self._state = None

    @property
    def native_value(self):
        return self._state

    @property
    def extra_state_attributes(self):
        module = self._coordinator.find_module(self._station_id, self._module_id)
        if module:
            attrs = {
                "module_id": module.id,
                "port": module.port,
                "position_x": module.x,
                "position_y": module.y,
            }
            if module.getLatestTime():
                attrs["last_updated"] = module.getLatestTime()
            return attrs
        return {}

    async def async_update(self):
        await self._coordinator.get_system()
        module = self._coordinator.find_module(self._station_id, self._module_id)
        if module:
            power = module.getCurrentPower()
            self._state = power if power is not None else 0
        else:
            self._state = 0


class HoymilesSolarModuleVoltageSensor(SensorEntity):
    def __init__(self, coordinator, name, station_id, module, device_info):
        self._coordinator = coordinator
        self._station_id = station_id
        self._module_id = module.id
        self._attr_name = f"{name} Voltage"
        self._attr_native_unit_of_measurement = UnitOfElectricPotential.VOLT
        self._attr_unique_id = f"hoymiles_nimbus_module_{module.id}_voltage"
        self._attr_device_class = "voltage"
        self._attr_state_class = "measurement"
        self._attr_device_info = device_info
        self._attr_icon = "mdi:flash"
        self._state = None

    @property
    def native_value(self):
        return self._state

    @property
    def extra_state_attributes(self):
        module = self._coordinator.find_module(self._station_id, self._module_id)
        if module:
            attrs = {
                "module_id": module.id,
                "port": module.port,
                "position_x": module.x,
                "position_y": module.y,
            }
            if module.getLatestTime():
                attrs["last_updated"] = module.getLatestTime()
            return attrs
        return {}

    async def async_update(self):
        await self._coordinator.get_system()
        module = self._coordinator.find_module(self._station_id, self._module_id)
        if module:
            latest_data_point = module.getLatestDataPoint()
            if latest_data_point and latest_data_point.volt is not None:
                self._state = float(latest_data_point.volt)
            else:
                self._state = 0
        else:
            self._state = 0


class HoymilesSolarModuleCurrentSensor(SensorEntity):
    def __init__(self, coordinator, name, station_id, module, device_info):
        self._coordinator = coordinator
        self._station_id = station_id
        self._module_id = module.id
        self._attr_name = f"{name} Current"
        self._attr_native_unit_of_measurement = UnitOfElectricCurrent.AMPERE
        self._attr_unique_id = f"hoymiles_nimbus_module_{module.id}_current"
        self._attr_device_class = "current"
        self._attr_state_class = "measurement"
        self._attr_device_info = device_info
        self._attr_icon = "mdi:current-ac"
        self._state = None

    @property
    def native_value(self):
        return self._state

    @property
    def extra_state_attributes(self):
        module = self._coordinator.find_module(self._station_id, self._module_id)
        if module:
            attrs = {
                "module_id": module.id,
                "port": module.port,
                "position_x": module.x,
                "position_y": module.y,
            }
            if module.getLatestTime():
                attrs["last_updated"] = module.getLatestTime()
            return attrs
        return {}

    async def async_update(self):
        await self._coordinator.get_system()
        module = self._coordinator.find_module(self._station_id, self._module_id)
        if module:
            latest_data_point = module.getLatestDataPoint()
            if latest_data_point and latest_data_point.ampere is not None:
                self._state = float(latest_data_point.ampere)
            else:
                self._state = 0
        else:
            self._state = 0
