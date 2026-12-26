"""Sensor manager - handles all sensor devices.

This module manages all sensor devices including:
- Temperature sensors (I2C: PCT2075/LM75, MCP9808)
- Dallas 1-Wire sensors (DS18B20, etc.)
- Power monitoring (INA219)
- Analog sensors (ADC)
"""

from __future__ import annotations

import asyncio
import logging
from typing import TYPE_CHECKING, Any

from boneio.const import (
    ADDRESS,
    DALLAS,
    FILTERS,
    ID,
    INA219,
    INA226,
    LM75,
    MCP_TEMP_9808,
    ON,
    ONEWIRE,
    PIN,
    SENSOR,
    SHOW_HA,
    UPDATE_INTERVAL,
    VIRTUAL_ENERGY_SENSOR,
)
from boneio.core.config.yaml_util import normalize_section
from boneio.core.utils import TimePeriod
from boneio.exceptions import EntriesFailed, FailedAtStart, I2CError, NotApplied, Reason, StartErrors, reason_of
from boneio.integration.homeassistant import (
    ha_adc_sensor_availabilty_message,
    ha_sensor_ina_availabilty_message,
    ha_sensor_temp_availabilty_message,
)

if TYPE_CHECKING:
    from boneio.components.sensor import VirtualEnergySensor
    from boneio.core.manager import Manager
    from boneio.hardware.onewire import DallasSensor
    from boneio.hardware.sensor.temperature import MCP9808, PCT2075
    from boneio.models.control import OutputEvent

# Type alias for all temperature sensors (I2C + Dallas)
TempSensorType = "PCT2075 | MCP9808 | DallasSensor"

_LOGGER = logging.getLogger(__name__)


class SensorManager:
    """Manages all sensors (temperature, power, analog).

    This manager handles:
    - I2C temperature sensors (PCT2075/LM75, MCP9808)
    - Dallas 1-Wire sensors (DS18B20, etc.)
    - INA219 power monitoring sensors
    - ADC analog sensors
    - Sensor initialization and updates
    - Home Assistant autodiscovery

    Args:
        manager: Parent Manager instance
        sensors: Dictionary of sensor configurations by type
        dallas: Dallas 1-Wire configuration
        adc: List of ADC sensor configurations
    """

    def __init__(
        self,
        manager: Manager,
        sensors: dict[str, list],
        dallas: dict[str, Any] | None,
        adc: list[dict] | None,
    ):
        """Initialize sensor manager."""
        self._manager = manager
        self._temp_sensors: list[PCT2075 | MCP9808 | DallasSensor] = []
        self._ina219_sensors = []
        self._ina226_sensors = []
        self._adc_sensors = []
        self._dallas_sensors: list[DallasSensor] = []
        self._system_sensors = []
        self._sun_sensors = []
        self._virtual_energy_sensors = []
        self._virtual_energy_sensor_configs = sensors.get(VIRTUAL_ENERGY_SENSOR, [])

        #: Why sensors did not come up with the controller; those on I2C are hardware errors.
        self.failed_at_start: FailedAtStart = {
            (section, section): StartErrors() for section in ("sensor", "adc", VIRTUAL_ENERGY_SENSOR)
        }

        # Configure all sensor types
        self._configure_temp_sensors(sensors=sensors)
        self._configure_ina219_sensors(sensors=sensors)
        self._configure_ina226_sensors(sensors=sensors)
        self._configure_dallas_sensors(dallas=dallas, sensors=sensors.get(ONEWIRE))
        self._configure_adc(adc_list=adc)
        self._configure_system_sensors()
        self.configure_sun_sensors()
        # Note: virtual_energy_sensors are configured after outputs are ready

        _LOGGER.info(
            "SensorManager initialized with %d temp sensors, %d INA219, %d INA226, %d ADC, %d Dallas, %d system",
            len(self._temp_sensors),
            len(self._ina219_sensors),
            len(self._ina226_sensors),
            len(self._adc_sensors),
            len(self._dallas_sensors),
            len(self._system_sensors),
        )

    # -------------------------------------------------------------------------
    # Temperature Sensors (I2C)
    # -------------------------------------------------------------------------

    def _configure_temp_sensors(self, sensors: dict) -> None:
        """Configure I2C temperature sensors (PCT2075/LM75, MCP9808).

        Args:
            sensors: Dictionary of sensor configurations
        """
        monitor = self._manager.overheat_monitor
        own = self._own_temp_sensor(sensors)
        for sensor_type, sensor_list in sensors.items():
            if sensor_type in (LM75, MCP_TEMP_9808):
                for sensor_config in sensor_list:
                    temp_sensor = self._create_temp_sensor(
                        sensor_type=sensor_type,
                        config=sensor_config,
                    )
                    if temp_sensor:
                        self._temp_sensors.append(temp_sensor)
                        if (sensor_type, sensor_config[ADDRESS]) == own and not monitor.attached:
                            interval = sensor_config.get(UPDATE_INTERVAL, TimePeriod(seconds=60))
                            temp_sensor._on_temperature = monitor.observe
                            monitor.attach(interval.total_seconds, temp_sensor.id)

    def _create_temp_sensor(self, sensor_type: str, config: dict) -> PCT2075 | MCP9808 | None:
        """Create a temperature sensor instance.

        Args:
            sensor_type: Type of sensor (lm75 or mcp9808)
            config: Sensor configuration dictionary

        Returns:
            Temperature sensor instance or None on error
        """
        if sensor_type == LM75:
            from boneio.hardware.sensor.temperature.pct2075 import PCT2075 as TempSensor
        elif sensor_type == MCP_TEMP_9808:
            from boneio.hardware.sensor.temperature.mcp9808 import MCP9808 as TempSensor
        else:
            return None

        name = config.get(ID)
        if not name:
            return None

        id = name.replace(" ", "")

        try:
            temp_sensor = TempSensor(
                id=id,
                name=name,
                i2c=self._manager._i2cbusio,
                address=config[ADDRESS],
                manager=self._manager,
                message_bus=self._manager._message_bus,
                topic_prefix=self._manager._topic_prefix,
                update_interval=config.get(UPDATE_INTERVAL, TimePeriod(seconds=60)),
                filters=config.get(FILTERS, []),
                unit_of_measurement=config.get("unit_of_measurement", "°C"),
            )
            payload = ha_sensor_temp_availabilty_message(
                id=id,
                name=name,
                config_helper=self._manager._config_helper,
                unit_of_measurement=temp_sensor.unit_of_measurement,
            )
            self._manager.publish_ha_discovery(id=id, ha_type=SENSOR, payload=payload)
            return temp_sensor
        except I2CError as err:
            _LOGGER.error("Can't configure temp sensor %s: %s", name, err)
            # Store error in manager for WebUI display
            self._manager._hardware_errors.append(
                {
                    "type": "sensor",
                    "sensor_type": "temperature",
                    "id": id,
                    "name": name,
                    "address": config.get(ADDRESS),
                    "error": str(err),
                    "message": f"Temperature sensor {name} at address 0x{config.get(ADDRESS, 0):02X}: {err}",
                }
            )
            return None

    def _own_temp_sensor(self, sensors: dict) -> tuple[str, int]:
        """Section and I2C address of the temperature sensor the controller itself has, going by its version.

        Any other one a person added, and it measures something else. A
        configuration without a version is told apart by what it holds: only
        versions 0.2 and 0.3 come without an LM75 at 0x48.
        """
        from boneio.factory_config import HARDWARE_SENSORS

        helper = self._manager._config_helper
        version = helper.version
        if not helper.version_given and not any(entry.get(ADDRESS) == 0x48 for entry in sensors.get(LM75, [])):
            version = "0.3"
        built_with = HARDWARE_SENSORS.get(version, HARDWARE_SENSORS["1.1"])
        return built_with["temp_sensor"], built_with["temp_address"]

    # -------------------------------------------------------------------------
    # INA219 Power Sensors
    # -------------------------------------------------------------------------

    def _configure_ina219_sensors(self, sensors: dict) -> None:
        """Configure INA219 power monitoring sensors.

        Args:
            sensors: Dictionary of sensor configurations
        """
        if not sensors.get(INA219):
            return

        for sensor_config in sensors[INA219]:
            ina219 = self._create_ina219_sensor(config=sensor_config)
            if ina219:
                self._ina219_sensors.append(ina219)

    def _attach_supply(self, ina, address: int, chip: str) -> None:
        """Feed the supply monitor from the board's own INA, when it reads true.

        A 1.x board whose configuration says ``ina219:`` (an old backup
        restored, or a board stamped 0.8 for want of its input board) reads its
        INA226 with the INA219's scale: 24 V shows as about 9.6 V. The monitor
        would then tell the owner to fix a supply that is fine, so it stays off
        and the mismatch is reported instead. The reverse needs no check: the
        INA226 driver refuses an INA219 chip.

        Args:
            ina: The INA coordinator just configured.
            address: Its I2C address.
            chip: ``"ina219"`` or ``"ina226"``, as configured.
        """
        from boneio.core.manager.supply_monitor import SUPPLY_INA_ADDRESS
        from boneio.hardware.i2c.ina226_driver import INA226_I2C

        monitor = getattr(self._manager, "supply_monitor", None)
        if monitor is None or address != SUPPLY_INA_ADDRESS:
            return
        if chip == "ina219" and INA226_I2C.detect(address):
            _LOGGER.warning(
                "The configuration has ina219 at 0x%02X, but the chip there is an INA226: "
                "its readings are about 0.4x the real values. Use 'ina226:' "
                "(and boneio.version 1.x). Supply voltage alarm is off.",
                address,
            )
            self._manager._hardware_errors.append(
                {
                    "type": "sensor",
                    "sensor_type": "ina219",
                    "id": str(address),
                    "name": "supply",
                    "address": address,
                    "error": Reason("the chip is an INA226 — configure ina226, not ina219"),
                    "message": f"INA219 configured at 0x{address:02X}, but the chip is an INA226",
                }
            )
            return
        ina._on_voltage = monitor.observe
        monitor.attach()

    def _create_ina219_sensor(self, config: dict):
        """Create INA219 sensor instance.

        Args:
            config: Sensor configuration dictionary

        Returns:
            INA219 sensor instance or None on error
        """
        from boneio.hardware.i2c import INA219

        address = config[ADDRESS]
        id = config.get(ID, str(address)).replace(" ", "")

        try:
            ina219 = INA219(
                id=id,
                address=address,
                sensors=config.get("sensors", []),
                manager=self._manager,
                message_bus=self._manager._message_bus,
                topic_prefix=self._manager._topic_prefix,
                update_interval=config.get(UPDATE_INTERVAL, TimePeriod(seconds=60)),
            )
            self._attach_supply(ina219, address, "ina219")
            # Send HA autodiscovery for each sub-sensor
            for sensor in ina219.sensors.values():
                payload = ha_sensor_ina_availabilty_message(
                    id=sensor.id,
                    name=sensor.name,
                    config_helper=self._manager._config_helper,
                    unit_of_measurement=sensor.unit_of_measurement,
                    device_class=sensor.device_class,
                )
                self._manager.publish_ha_discovery(id=sensor.id, ha_type=SENSOR, payload=payload)
            return ina219
        except I2CError as err:
            _LOGGER.error("Can't configure INA219 sensor: %s", err)
            # Store error in manager for WebUI display
            self._manager._hardware_errors.append(
                {
                    "type": "sensor",
                    "sensor_type": "ina219",
                    "id": id,
                    "name": id,
                    "address": address,
                    "error": str(err),
                    "message": f"INA219 sensor at address 0x{address:02X}: {err}",
                }
            )
            return None

    # -------------------------------------------------------------------------
    # INA226 Power Sensors (boneIO v1.0)
    # -------------------------------------------------------------------------

    def _configure_ina226_sensors(self, sensors: dict) -> None:
        """Configure INA226 power monitoring sensors.

        Args:
            sensors: Dictionary of sensor configurations
        """
        if not sensors.get(INA226):
            return

        for sensor_config in sensors[INA226]:
            ina226 = self._create_ina226_sensor(config=sensor_config)
            if ina226:
                self._ina226_sensors.append(ina226)

    def _create_ina226_sensor(self, config: dict):
        """Create INA226 sensor instance.

        Args:
            config: Sensor configuration dictionary

        Returns:
            INA226 sensor instance or None on error
        """
        from boneio.hardware.i2c import INA226

        address = config[ADDRESS]
        id = config.get(ID, str(address)).replace(" ", "")

        try:
            ina226 = INA226(
                id=id,
                address=address,
                sensors=config.get("sensors", []),
                r_shunt=config.get("r_shunt", 0.05),
                max_current=config.get("max_current", 1.5),
                manager=self._manager,
                message_bus=self._manager._message_bus,
                topic_prefix=self._manager._topic_prefix,
                update_interval=config.get(UPDATE_INTERVAL, TimePeriod(seconds=60)),
            )
            self._attach_supply(ina226, address, "ina226")
            # Send HA autodiscovery for each sub-sensor
            for sensor in ina226.sensors.values():
                payload = ha_sensor_ina_availabilty_message(
                    id=sensor.id,
                    name=sensor.name,
                    config_helper=self._manager._config_helper,
                    unit_of_measurement=sensor.unit_of_measurement,
                    device_class=sensor.device_class,
                )
                self._manager.publish_ha_discovery(id=sensor.id, ha_type=SENSOR, payload=payload)
            return ina226
        except I2CError as err:
            _LOGGER.error("Can't configure INA226 sensor: %s", err)
            self._manager._hardware_errors.append(
                {
                    "type": "sensor",
                    "sensor_type": "ina226",
                    "id": id,
                    "name": id,
                    "address": address,
                    "error": str(err),
                    "message": f"INA226 sensor at address 0x{address:02X}: {err}",
                }
            )
            return None

    # -------------------------------------------------------------------------
    # Dallas 1-Wire Sensors
    # -------------------------------------------------------------------------

    def _configure_dallas_sensors(
        self,
        dallas: dict | None,
        sensors: list | None,
    ) -> None:
        """Configure Dallas 1-Wire sensors.

        Hardware communication is handled by kernel modules (ds2482, w1-therm).
        This method only creates sensor wrapper objects.

        Args:
            dallas: Dallas GPIO configuration (deprecated, kept for backward compat)
            sensors: List of sensor configurations
        """
        if not sensors:
            return

        # Create sensor instances
        errors = self.failed_at_start["sensor", "sensor"]
        for sensor_config in sensors:
            address = sensor_config.get("address")

            if not address:
                _LOGGER.warning("Sensor config missing address, skipping")
                errors.append(Reason(f"sensor '{sensor_config.get(ID) or ''}': no address"))
                continue

            _LOGGER.debug("Configuring 1-Wire sensor at address %s", address)

            # Create sensor instance
            sensor = self._create_dallas_sensor(
                address=address,
                sensor_config=sensor_config,
                errors=errors,
            )
            if sensor:
                self._dallas_sensors.append(sensor)
                self._temp_sensors.append(sensor)

    def scan_onewire_buses(self) -> list[dict]:
        """Scan 1-Wire devices via kernel w1 subsystem.

        Returns:
            List of dicts with keys: bus_id, address, address_esphome, family,
            family_name, configured (whether sensor is already in config).
        """
        from pathlib import Path

        from boneio.core.config.onewire_address import esphome_address

        # Family code -> human-readable name
        family_names: dict[str, str] = {
            "28": "DS18B20",
            "10": "DS18S20",
            "22": "DS1822",
            "3B": "DS1825",
            "42": "DS28EA00",
        }

        # Collect normalized addresses already configured
        configured_normalized: set[str] = set()
        for sensor in self._dallas_sensors:
            if hasattr(sensor, "_address") and sensor._address:
                addr = str(sensor._address).upper().replace("-", "")
                configured_normalized.add(addr)

        results: list[dict] = []

        # Scan kernel 1-Wire subsystem (/sys/bus/w1/devices)
        w1_sys_dir = Path("/sys/bus/w1/devices")
        if not w1_sys_dir.is_dir():
            _LOGGER.warning(
                "No kernel 1-Wire subsystem found at /sys/bus/w1/devices. "
                "Ensure ds2482 and w1-therm kernel modules are loaded."
            )
            return results

        _LOGGER.info("Scanning 1-Wire devices via kernel subsystem (/sys/bus/w1/devices)...")
        try:
            for item in w1_sys_dir.iterdir():
                if item.name.startswith("w1_bus_master"):
                    continue
                # item.name is e.g. "28-0000098c7df0"
                raw_id = item.name.upper()
                clean_addr = raw_id.replace("-", "")
                family_code = clean_addr[:2] if len(clean_addr) >= 2 else "28"
                is_configured = clean_addr in configured_normalized
                try:
                    address_esphome = esphome_address(item.name)
                except ValueError:
                    address_esphome = None

                results.append({
                    "bus_id": "kernel",
                    "address": item.name,
                    "address_esphome": address_esphome,
                    "family": family_code,
                    "family_name": family_names.get(family_code, f"Unknown (0x{family_code})"),
                    "configured": is_configured,
                })
            if results:
                _LOGGER.info("Kernel 1-Wire scan: found %d device(s)", len(results))
        except Exception as err:
            _LOGGER.error("Failed scanning /sys/bus/w1/devices: %s", err)

        return results


    def _find_dallas_gpio_devices(self, bus_id: str) -> dict[str, str]:
        """Scan for Dallas sensors using Linux kernel w1 subsystem.

        Uses w1thermsensor library which interfaces with the kernel's
        1-Wire driver (w1-gpio, w1-therm modules).

        Args:
            bus_id: Bus identifier

        Returns:
            Dictionary mapping device addresses to bus IDs
        """
        out: dict[str, str] = {}
        try:
            from w1thermsensor import W1ThermSensor
            from w1thermsensor.errors import KernelModuleLoadError

            try:
                sensors = W1ThermSensor.get_available_sensors()
                for sensor in sensors:
                    # W1ThermSensor uses hw_id format like "0215c2c917ff"
                    _addr = sensor.id
                    _LOGGER.debug("Found Dallas GPIO device on bus %s with address %s", bus_id, _addr)
                    out[_addr] = bus_id
            except KernelModuleLoadError as err:
                _LOGGER.error("Can't load kernel module for Dallas sensors: %s", err)
        except ImportError as err:
            _LOGGER.error("w1thermsensor not installed: %s", err)
        except Exception as err:
            _LOGGER.error("Problem scanning Dallas GPIO bus: %s", err)
        return out

    @staticmethod
    def _dallas_id(sensor_config: dict) -> str:
        """A 1-Wire sensor's ID: explicit id > address."""
        return str(sensor_config.get(ID) or sensor_config.get(ADDRESS)).replace(" ", "_").replace("-", "_")

    def _create_dallas_sensor(
        self,
        address: str,
        sensor_config: dict,
        errors: list[str] | None = None,
    ) -> DallasSensor | None:
        """Create Dallas temperature sensor instance.

        Args:
            address: Device address
            sensor_config: Sensor configuration dict
            errors: Why there is none is added here.

        Returns:
            DallasSensor instance or None
        """
        # Use name from config, fallback to id, then address
        display_name = sensor_config.get("name") or sensor_config.get(ID) or address
        sensor_id = self._dallas_id(sensor_config)

        try:
            from boneio.hardware.onewire import DallasSensor

            sensor = DallasSensor(
                manager=self._manager,
                message_bus=self._manager._message_bus,
                topic_prefix=self._manager._topic_prefix,
                address=address,
                id=sensor_id,
                name=display_name,
                update_interval=sensor_config.get(UPDATE_INTERVAL, TimePeriod(seconds=60)),
                filters=sensor_config.get(FILTERS, []),
            )
            sensor.area = sensor_config.get("area")
            sensor.show_in_ha = sensor_config.get(SHOW_HA, True)
            if sensor.show_in_ha:
                payload = ha_sensor_temp_availabilty_message(
                    id=sensor.id,
                    name=sensor.name,
                    config_helper=self._manager._config_helper,
                    unit_of_measurement=sensor_config.get("unit_of_measurement", "°C"),
                    area=sensor.area,
                )
                self._manager.publish_ha_discovery(id=sensor.id, ha_type=SENSOR, payload=payload)
            return sensor
        except Exception as err:
            _LOGGER.error("Failed to create Dallas sensor %s: %s", address, err)
            if errors is not None:
                errors.append(reason_of(err, f"sensor '{sensor_config.get(ID) or address}'"))
            return None

    # -------------------------------------------------------------------------
    # ADC Analog Sensors
    # -------------------------------------------------------------------------

    def _configure_adc(self, adc_list: list[dict] | None) -> None:
        """Configure ADC analog sensors.

        Args:
            adc_list: List of ADC sensor configurations
        """
        if not adc_list:
            return

        from boneio.hardware.analog import initialize_adc

        initialize_adc()

        for gpio in adc_list:
            sensor = self._create_adc_sensor(gpio)
            if sensor:
                self._adc_sensors.append(sensor)
            else:
                why = "it could not be read" if gpio.get(PIN) else "no pin"
                self.failed_at_start["adc", "adc"].append(Reason(f"adc '{self._adc_id(gpio) or ''}': {why}"))

    @staticmethod
    def _adc_id(gpio: dict) -> str:
        """An ADC sensor's ID: explicit id > name (slugified) > pin."""
        if gpio.get(ID):
            return str(gpio[ID]).replace(" ", "")
        if gpio.get("name"):
            return str(gpio["name"]).replace(" ", "_").lower()
        return gpio.get(PIN)

    def _create_adc_sensor(self, gpio: dict):
        """Create ADC sensor instance.

        ID generation follows precedence: explicit id > name (slugified) > pin.
        Display name follows: name > id > pin.

        Args:
            gpio: GPIO configuration dictionary

        Returns:
            ADC sensor instance or None on error
        """
        from boneio.hardware.analog import GpioADCSensor

        pin = gpio.get(PIN)
        if not pin:
            return None

        id = self._adc_id(gpio)
        explicit_id = gpio.get(ID)
        config_name = gpio.get("name")

        # Display name: name > id > pin
        name = config_name or explicit_id or pin

        try:
            sensor = GpioADCSensor(
                id=id,
                pin=pin,
                name=name,
                manager=self._manager,
                message_bus=self._manager._message_bus,
                topic_prefix=self._manager._topic_prefix,
                update_interval=gpio.get(UPDATE_INTERVAL, TimePeriod(seconds=60)),
                filters=gpio.get(FILTERS, []),
            )
            sensor.area = gpio.get("area")
            sensor.show_in_ha = gpio.get(SHOW_HA, True)
            if sensor.show_in_ha:
                payload = ha_adc_sensor_availabilty_message(
                    id=id,
                    name=name,
                    config_helper=self._manager._config_helper,
                    area=sensor.area,
                )
                self._manager.publish_ha_discovery(id=id, ha_type=SENSOR, payload=payload)
            return sensor
        except I2CError as err:
            _LOGGER.error("Can't configure ADC sensor %s: %s", id, err)
            return None

    # -------------------------------------------------------------------------
    # Getters
    # -------------------------------------------------------------------------

    def get_temp_sensor(self, id: str) -> PCT2075 | MCP9808 | DallasSensor | None:
        """Get temperature sensor by ID.

        Args:
            id: Sensor identifier

        Returns:
            Temperature sensor instance or None
        """
        for sensor in self._temp_sensors:
            if sensor.id == id:
                return sensor
        return None

    def get_all_temp_sensors(self) -> list:
        """Get all temperature sensors.

        Returns:
            List of temperature sensors
        """
        return self._temp_sensors

    def get_dallas_sensors(self) -> list:
        """Get all Dallas sensors.

        Returns:
            List of Dallas sensors
        """
        return self._dallas_sensors

    def get_virtual_energy_sensors(self) -> list[VirtualEnergySensor]:
        """Get all virtual energy sensors.

        Returns:
            List of VirtualEnergySensor instances
        """
        return self._virtual_energy_sensors

    def _adopt(self, sensor: Any, config: dict, name: str) -> None:
        """Give a sensor that stays what its reloaded entry says; it reads again at once if that changes its reading."""
        sensor._name = name
        reading = (config[FILTERS], config[UPDATE_INTERVAL])
        if reading != (sensor._filters, sensor._update_interval):
            sensor._filters, sensor._update_interval = reading
            sensor.request_update()
        sensor.area = config.get("area")
        sensor.show_in_ha = config[SHOW_HA]
        if not sensor.show_in_ha:
            self._withdraw_discovery(sensor)

    def _discard(self, sensor: Any) -> None:
        """Stop a sensor that is no longer configured and take it out of Home Assistant."""
        sensor.stop_updates()
        self._withdraw_discovery(sensor)

    def _withdraw_discovery(self, sensor: Any) -> None:
        """Take a sensor out of Home Assistant; nothing happens when it is not there."""
        helper = self._manager._config_helper
        for ha_type, topic in helper.get_autodiscovery_topics_for_id(sensor.id):
            if ha_type == SENSOR:  # another kind of entity may have the same id
                # HA requires a zero-length retained message.
                self._manager.send_message(topic=topic, payload=None, retain=True)
                helper.remove_autodiscovery_msg(ha_type, topic)

    async def reload_dallas_sensors(self) -> None:
        """Reload Dallas sensor configuration from file.

        This handles:
        - Adding new sensors
        - Removing deleted sensors
        - Updating existing sensor configurations

        Raises:
            RuntimeError: Some entries do not work. Raised at the end: the
                others are reloaded.
        """
        from boneio.const import SENSOR as SENSOR_SECTION

        _LOGGER.info("Reloading Dallas sensors configuration")

        # Get config from ConfigHelper (already reloaded by Manager)
        config = self._manager._config_helper.get_config()
        written = entries = config.get(SENSOR_SECTION) or []
        errors: list[str] = [Reason(f"sensor '{s.get(ID) or ''}': no address") for s in entries if not s.get(ADDRESS)]
        # The fast reload reads raw YAML: a sensor needs the interval and the
        # filters startup would have made of it.
        running = {sensor.id for sensor in self._dallas_sensors}
        entries = normalize_section(
            SENSOR_SECTION, [s for s in entries if s.get(ADDRESS)], errors, lambda s: self._dallas_id(s) in running
        )

        # By address and ID: the topic is set from the ID as a sensor is
        # built, so one with another ID is another sensor.
        wanted = {(s[ADDRESS], self._dallas_id(s)): s for s in entries}
        current = {(s.address, s.id): s for s in self._dallas_sensors}
        _LOGGER.debug("Dallas sensors - current: %s, new: %s", list(current), list(wanted))

        # One whose entry does not read goes on as it was.
        unread = {self._dallas_id(s) for s in written} - {sensor_id for _, sensor_id in wanted}
        for sensor in [s for s in self._dallas_sensors if (s.address, s.id) not in wanted and s.id not in unread]:
            _LOGGER.info("Removing Dallas sensor: %s (id: %s)", sensor.address, sensor.id)
            self._discard(sensor)
            self._dallas_sensors.remove(sensor)
            self._temp_sensors.remove(sensor)

        for key, sensor_config in wanted.items():
            if (sensor := current.get(key)) is not None:
                self._adopt(sensor, sensor_config, sensor_config.get("name") or sensor_config.get(ID) or key[0])
                if sensor.show_in_ha:
                    payload = ha_sensor_temp_availabilty_message(
                        id=sensor.id,
                        name=sensor.name,
                        config_helper=self._manager._config_helper,
                        unit_of_measurement=sensor_config["unit_of_measurement"],
                        area=sensor.area,
                    )
                    self._manager.publish_ha_discovery(id=sensor.id, ha_type=SENSOR, payload=payload)
                continue
            _LOGGER.info("Adding new Dallas sensor: %s", key)
            sensor = self._create_dallas_sensor(address=key[0], sensor_config=sensor_config, errors=errors)
            if sensor:
                self._dallas_sensors.append(sensor)
                self._temp_sensors.append(sensor)

        _LOGGER.info("Dallas sensors reload complete. Total: %d", len(self._dallas_sensors))

        # Broadcast updated states to WebSocket clients
        await self._broadcast_all_sensor_states()
        if errors:
            raise EntriesFailed(errors)

    async def _broadcast_all_sensor_states(self) -> None:
        """Broadcast current state of all sensors via WebSocket.

        This is called after reload to ensure frontend receives
        the updated sensor list immediately.
        """
        import time

        timestamp = time.time()

        # Update all Dallas sensors
        for sensor in self._dallas_sensors:
            try:
                await sensor.async_update(timestamp)
            except Exception as e:
                _LOGGER.debug("Error broadcasting sensor state %s: %s", sensor.id, e)

        # Update all I2C temperature sensors
        for sensor in self._temp_sensors:
            if sensor not in self._dallas_sensors:  # Avoid duplicates
                try:
                    await sensor.async_update(timestamp)
                except Exception as e:
                    _LOGGER.debug("Error broadcasting sensor state %s: %s", sensor.id, e)

        # Sun sensors — cheap to recompute and otherwise up to a minute stale
        # in a panel that has just thrown its state away.
        for sensor in self._sun_sensors:
            try:
                await sensor.async_update(timestamp)
            except Exception as e:
                _LOGGER.debug("Error broadcasting sensor state %s: %s", sensor.id, e)

    async def reload_adc_sensors(self) -> None:
        """Reload ADC sensor configuration from file.

        This handles:
        - Adding new ADC sensors
        - Removing deleted ADC sensors (including HA discovery cleanup)
        - Updating existing sensor configurations (filters, update_interval, show_in_ha)

        Raises:
            RuntimeError: Some entries do not work. Raised at the end: the
                others are reloaded.
        """
        from boneio.const import ADC

        _LOGGER.info("Reloading ADC sensors configuration")

        # Get config from ConfigHelper (already reloaded by Manager)
        config = self._manager._config_helper.get_config()
        written = entries = config.get(ADC) or []
        errors: list[str] = [
            Reason(f"adc '{s.get(ID) or s.get('name') or ''}': no pin") for s in entries if not s.get(PIN)
        ]
        # The fast reload reads raw YAML: a sensor needs the interval and the
        # filters startup would have made of it.
        running = {sensor.id for sensor in self._adc_sensors}
        entries = normalize_section(ADC, [s for s in entries if s.get(PIN)], errors, lambda s: self._adc_id(s) in running)

        # By pin and ID: the topic is set from the ID as a sensor is built, so
        # one with another ID is another sensor.
        wanted = {(c[PIN], self._adc_id(c)): c for c in entries}
        current = {(s._pin, s.id): s for s in self._adc_sensors}
        _LOGGER.debug("ADC sensors - current: %s, new: %s", list(current), list(wanted))

        # One whose entry does not read goes on as it was.
        unread = {self._adc_id(c) for c in written} - {sensor_id for _, sensor_id in wanted}
        for sensor in [s for s in self._adc_sensors if (s._pin, s.id) not in wanted and s.id not in unread]:
            _LOGGER.info("Removing ADC sensor on pin %s (id: %s)", sensor._pin, sensor.id)
            self._discard(sensor)
            self._adc_sensors.remove(sensor)

        # Ensure ADC is initialized if adding new sensors
        if wanted.keys() - current.keys():
            from boneio.hardware.analog import initialize_adc

            initialize_adc()

        for key, sensor_config in wanted.items():
            pin = key[0]
            name = sensor_config.get("name") or sensor_config.get(ID) or pin
            if (sensor := current.get(key)) is not None:
                self._adopt(sensor, sensor_config, name)
                if sensor.show_in_ha:
                    payload = ha_adc_sensor_availabilty_message(
                        id=sensor.id,
                        name=name,
                        config_helper=self._manager._config_helper,
                        area=sensor.area,
                    )
                    self._manager.publish_ha_discovery(id=sensor.id, ha_type=SENSOR, payload=payload)
                continue
            _LOGGER.info("Adding new ADC sensor on pin %s", pin)
            try:
                sensor = self._create_adc_sensor(sensor_config)
            except Exception as err:
                _LOGGER.error("Can't configure ADC sensor on pin %s: %s", pin, err)
                errors.append(reason_of(err, f"adc '{name}'"))
                continue
            if sensor:
                self._adc_sensors.append(sensor)

        _LOGGER.info("ADC sensors reload complete. Total: %d", len(self._adc_sensors))

        # Broadcast updated states to WebSocket clients
        await self._broadcast_adc_states()
        if errors:
            raise EntriesFailed(errors)

    async def _broadcast_adc_states(self) -> None:
        """Broadcast current state of all ADC sensors via WebSocket.

        Called after reload to ensure frontend receives updated sensor list.
        Emits SensorEvent for each ADC sensor so WebSocket clients see them.
        """
        from boneio.models.control import SensorEvent, SensorState

        for sensor in self._adc_sensors:
            try:
                self._manager.event_bus.trigger_event(
                    SensorEvent(
                        entity_id=sensor.id,
                        state=SensorState(
                            id=sensor.id,
                            name=sensor.name,
                            state=sensor.state,
                            unit="V",
                            timestamp=getattr(sensor, "_timestamp", None),
                        ),
                    )
                )
            except Exception as e:
                _LOGGER.debug("Error broadcasting ADC sensor state %s: %s", sensor.id, e)

    def get_ina219_sensors(self) -> list:
        """Get all INA219 sensors.

        Returns:
            List of INA219 sensors
        """
        return self._ina219_sensors

    def get_ina226_sensors(self) -> list:
        """Get all INA226 sensors.

        Returns:
            List of INA226 sensors
        """
        return self._ina226_sensors

    def get_adc_sensors(self) -> list:
        """Get all ADC sensors.

        Returns:
            List of ADC sensors
        """
        return self._adc_sensors

    def get_system_sensors(self) -> list:
        """Get all system sensors (disk, memory, CPU).

        Returns:
            List of system sensors
        """
        return self._system_sensors

    # -------------------------------------------------------------------------
    # System Sensors (Disk, Memory, CPU)
    # -------------------------------------------------------------------------

    def _configure_system_sensors(self) -> None:
        """Configure system monitoring sensors (disk, memory, CPU).

        Creates sensors for monitoring system resources and sends
        HA autodiscovery messages for each.

        For disk sensors, auto-detects mounted partitions:
        - eMMC (/dev/mmcblk1) → "eMMC Usage"
        - SD card (/dev/mmcblk0) → "SD Card Usage"
        - Other root partitions → "System Disk Usage"
        """
        from boneio.core.sensor.system import (
            CpuUsageSensor,
            DiskUsageSensor,
            MemoryUsageSensor,
            detect_disk_sensors,
        )
        from boneio.integration.homeassistant import ha_sensor_system_availabilty_message

        # Disk Usage Sensors — auto-detect all connected disks
        disk_configs = detect_disk_sensors()
        for disk_cfg in disk_configs:
            disk_sensor = DiskUsageSensor(
                manager=self._manager,
                message_bus=self._manager._message_bus,
                topic_prefix=self._manager._topic_prefix,
                mount_point=disk_cfg["mount_point"],
                sensor_id=disk_cfg["id"],
                name=disk_cfg["name"],
            )
            self._system_sensors.append(disk_sensor)
            payload = ha_sensor_system_availabilty_message(
                id=disk_sensor.id,
                name=disk_sensor.name,
                config_helper=self._manager._config_helper,
                unit_of_measurement="%",
                icon=disk_cfg["icon"],
            )
            self._manager.publish_ha_discovery(id=disk_sensor.id, ha_type=SENSOR, payload=payload)

        # Memory Usage Sensor
        memory_sensor = MemoryUsageSensor(
            manager=self._manager,
            message_bus=self._manager._message_bus,
            topic_prefix=self._manager._topic_prefix,
        )
        self._system_sensors.append(memory_sensor)
        payload = ha_sensor_system_availabilty_message(
            id=memory_sensor.id,
            name=memory_sensor.name,
            config_helper=self._manager._config_helper,
            unit_of_measurement="%",
            icon="mdi:memory",
        )
        self._manager.publish_ha_discovery(id=memory_sensor.id, ha_type=SENSOR, payload=payload)

        # CPU Usage Sensor
        cpu_sensor = CpuUsageSensor(
            manager=self._manager,
            message_bus=self._manager._message_bus,
            topic_prefix=self._manager._topic_prefix,
        )
        self._system_sensors.append(cpu_sensor)
        payload = ha_sensor_system_availabilty_message(
            id=cpu_sensor.id,
            name=cpu_sensor.name,
            config_helper=self._manager._config_helper,
            unit_of_measurement="%",
            icon="mdi:cpu-64-bit",
        )
        self._manager.publish_ha_discovery(id=cpu_sensor.id, ha_type=SENSOR, payload=payload)

        _LOGGER.info(
            "Configured %d system sensors: %s", len(self._system_sensors), [s.id for s in self._system_sensors]
        )

    def get_sun_sensors(self) -> list:
        """Sensors derived from the Sun's position.

        Returns:
            The sun sensors, empty when no location is configured.
        """
        return self._sun_sensors

    #: id → (unit, device_class, state_class, icon) for the discovery messages.
    #: A table rather than six call sites: the only thing that differs between
    #: these sensors is how Home Assistant should render them.
    _SUN_SENSOR_PRESENTATION: dict[str, tuple] = {
        "sun_elevation": ("°", None, "measurement", "mdi:sun-angle"),
        "sun_azimuth": ("°", None, "measurement", "mdi:compass-outline"),
        "sun_phase": (None, None, None, "mdi:theme-light-dark"),
        "sun_next_sunrise": (None, "timestamp", None, "mdi:weather-sunset-up"),
        "sun_next_sunset": (None, "timestamp", None, "mdi:weather-sunset-down"),
    }

    def configure_sun_sensors(self) -> None:
        """Create the sun sensors, if the device knows where it is.

        Safe to call again after the location is configured: it does nothing
        when the sensors already exist, so a reload that adds coordinates can
        bring them up without a restart.
        """
        from boneio.core.sensor.sun import build_sun_sensors

        if self._sun_sensors:
            return

        sensors = build_sun_sensors(
            manager=self._manager,
            message_bus=self._manager._message_bus,
            topic_prefix=self._manager._topic_prefix,
        )
        if not sensors:
            _LOGGER.debug("No location configured, so no sun sensors.")
            return

        self._sun_sensors.extend(sensors)
        self._publish_sun_discovery()
        _LOGGER.info(
            "Configured %d sun sensors: %s", len(sensors), [s.id for s in sensors]
        )

    def _publish_sun_discovery(self) -> None:
        """Send Home Assistant discovery for every sun sensor."""
        from boneio.integration.homeassistant import (
            ha_sun_binary_sensor_message,
            ha_sun_sensor_message,
        )

        for sensor in self._sun_sensors:
            if sensor.id == "sun_above_horizon":
                payload = ha_sun_binary_sensor_message(
                    id=sensor.id,
                    name=sensor.name,
                    config_helper=self._manager._config_helper,
                    icon="mdi:white-balance-sunny",
                )
                self._manager.publish_ha_discovery(
                    id=sensor.id, ha_type="binary_sensor", payload=payload
                )
                continue

            unit, device_class, state_class, icon = self._SUN_SENSOR_PRESENTATION.get(
                sensor.id, (None, None, None, "mdi:weather-sunny")
            )
            payload = ha_sun_sensor_message(
                id=sensor.id,
                name=sensor.name,
                config_helper=self._manager._config_helper,
                unit_of_measurement=unit,
                device_class=device_class,
                state_class=state_class,
                icon=icon,
            )
            self._manager.publish_ha_discovery(
                id=sensor.id, ha_type=SENSOR, payload=payload
            )

    def configure_virtual_energy_sensors(self) -> None:
        """Configure virtual energy sensors after outputs are initialized.

        This must be called after OutputsManager has configured all outputs,
        as virtual energy sensors need references to output objects.
        """
        from boneio.components.sensor import VirtualEnergySensor
        from boneio.core.utils.util import sanitize_string
        from boneio.integration.homeassistant import ha_virtual_energy_sensor_availabilty_message

        # Track used IDs to detect duplicates
        used_ids: set[str] = set()

        def left_out(why: str, lacks: list[str] | None = None) -> None:
            self.failed_at_start[VIRTUAL_ENERGY_SENSOR, VIRTUAL_ENERGY_SENSOR].append(
                Reason(f"virtual energy sensor '{config.get(ID) or sanitize_string(name or '')}': {why}", lacks=lacks)
            )

        for config in self._virtual_energy_sensor_configs:
            name = config.get("name")
            output_id = config.get("output_id")
            sensor_type = config.get("sensor_type")

            if not name or not output_id or not sensor_type:
                _LOGGER.error(
                    "Invalid virtual_energy_sensor config: name=%s, output_id=%s, sensor_type=%s",
                    name,
                    output_id,
                    sensor_type,
                )
                left_out("no name, output_id or sensor_type")
                continue

            # Get the output reference
            output = self._manager.outputs.get_output(output_id)
            if not output:
                _LOGGER.error("Output '%s' not found for virtual_energy_sensor '%s'", output_id, name)
                left_out(f"output '{output_id}' not found", lacks=[output_id])
                continue

            # Generate ID if not provided
            sensor_id = config.get("id") or sanitize_string(name)

            # Check for duplicate IDs
            if sensor_id in used_ids:
                _LOGGER.error("Duplicate virtual_energy_sensor ID '%s' (from name '%s'). Skipping.", sensor_id, name)
                left_out("another one has this id; the first one is used")
                continue
            used_ids.add(sensor_id)

            area = config.get("area")

            # Get power_usage or flow_rate based on sensor_type
            power_usage = config.get("power_usage") if sensor_type == "power" else None
            flow_rate = config.get("flow_rate") if sensor_type == "water" else None

            if sensor_type == "power" and power_usage is None:
                _LOGGER.error("power_usage required for sensor_type='power' in virtual_energy_sensor '%s'", name)
                left_out("no power_usage")
                continue
            if sensor_type == "water" and flow_rate is None:
                _LOGGER.error("flow_rate required for sensor_type='water' in virtual_energy_sensor '%s'", name)
                left_out("no flow_rate")
                continue

            # Create the sensor
            sensor = VirtualEnergySensor(
                id=sensor_id,
                name=name,
                output=output,
                message_bus=self._manager._message_bus,
                event_bus=self._manager._event_bus,
                loop=self._manager.loop,
                topic_prefix=self._manager._topic_prefix,
                sensor_type=sensor_type,
                power_usage=power_usage,
                flow_rate=flow_rate,
                area=area,
                state_manager=self._manager.state_manager,
                publishes=self._manager._config_helper.publish_own is not False,
            )
            self._virtual_energy_sensors.append(sensor)

            # Register event listener to track output state changes
            self._manager._event_bus.add_event_listener(
                event_type="output",
                entity_id=output_id,
                listener_id=f"virtual_energy_{sensor_id}",
                target=lambda event, s=sensor: self._on_output_state_change(event, s),
            )

            # Send HA autodiscovery
            self._publish_virtual_energy_discovery(
                sensor_id=sensor_id,
                name=name,
                sensor_type=sensor_type,
                area=area,
                output_id=output_id,
            )

            # Start tracking if output is already ON
            if output.state == ON:
                sensor.start_tracking()

            _LOGGER.info(
                "Configured virtual_energy_sensor: id=%s, name=%s, output=%s, type=%s",
                sensor_id,
                name,
                output_id,
                sensor_type,
            )

        if self._virtual_energy_sensors:
            _LOGGER.info("Configured %d virtual energy sensors", len(self._virtual_energy_sensors))

    def _on_output_state_change(self, event: OutputEvent, sensor: VirtualEnergySensor) -> None:
        """Handle output state change for virtual energy sensor."""
        if not event:
            return

        output_state = getattr(event, "state", None)
        if not output_state:
            return

        state_value = getattr(output_state, "state", None)
        if state_value == ON:
            sensor.start_tracking()
        else:
            sensor.stop_tracking()

    def rebind_outputs(self) -> None:
        """Point virtual energy sensors at the outputs registered now.

        Called after an output reload, which rebuilds outputs as new objects.
        """
        outputs = self._manager.outputs
        for sensor in self._virtual_energy_sensors:
            sensor.rebind_output(lambda o: outputs.resolve_current(o, holder=f"Energy sensor '{sensor.id}'"))

    async def reload_virtual_energy_sensors(self) -> None:
        """Reload virtual energy sensor configuration from file.

        This handles:
        - Adding new sensors
        - Removing deleted sensors
        - Updating existing sensor configurations

        Raises:
            RuntimeError: Some entries do not work. Raised at the end: the
                others are reloaded.
        """
        from boneio.components.sensor import VirtualEnergySensor
        from boneio.core.utils.util import sanitize_string
        from boneio.integration.homeassistant import ha_virtual_energy_sensor_availabilty_message

        _LOGGER.info("Reloading virtual energy sensors configuration")

        # Get config from ConfigHelper (already reloaded by Manager)
        config = self._manager._config_helper.get_config()
        # The fast reload reads raw YAML: "60W" has to become the number
        # startup would have made of it before a sensor multiplies by it.
        errors: list[str] = []
        new_configs = normalize_section(VIRTUAL_ENERGY_SENSOR, config.get(VIRTUAL_ENERGY_SENSOR) or [], errors)

        # Get current and new sensor IDs, detecting duplicates
        current_ids = {s.id for s in self._virtual_energy_sensors}
        by_id: dict[str, dict] = {}
        for cfg in new_configs:
            sensor_id = cfg.get("id") or sanitize_string(cfg.get("name", ""))
            if sensor_id in by_id:
                _LOGGER.error(
                    "Duplicate virtual_energy_sensor ID '%s' detected. Only first occurrence will be used.",
                    sensor_id,
                )
                errors.append(Reason(f"virtual energy sensor '{sensor_id}': another one has this id; the first one is used"))
            elif sensor_id:
                by_id[sensor_id] = cfg
        new_configs = list(by_id.values())
        new_ids = set(by_id)

        _LOGGER.debug("Virtual energy sensors - current: %s, new: %s", current_ids, new_ids)

        # Find sensors to add and remove
        to_add = new_ids - current_ids
        to_remove = current_ids - new_ids

        # Remove deleted sensors
        for sensor_id in to_remove:
            for sensor in self._virtual_energy_sensors[:]:
                if sensor.id == sensor_id:
                    _LOGGER.info("Removing virtual energy sensor: %s", sensor_id)

                    # Stop tracking
                    sensor.stop_tracking()
                    try:
                        await sensor.close()
                    except Exception as e:
                        _LOGGER.debug("Unsubscribing energy sensor %s failed: %s", sensor_id, e)

                    # Remove event listener
                    self._manager._event_bus.remove_event_listener(
                        event_type="output",
                        listener_id=f"virtual_energy_{sensor_id}",
                    )

                    # Remove HA autodiscovery for both power/energy or flow/water sensors
                    for suffix in ["_power", "_energy", "_flow", "_water"]:
                        full_id = f"{sensor_id}{suffix}"
                        matching_topics = self._manager._config_helper.get_autodiscovery_topics_for_id(full_id)
                        for ha_type, topic in matching_topics:
                            _LOGGER.debug("Removing HA Discovery for sensor %s: %s", full_id, topic)
                            self._manager.send_message(topic=topic, payload=None, retain=True)
                            self._manager._config_helper.remove_autodiscovery_msg(ha_type, topic)

                    # Remove from list
                    self._virtual_energy_sensors.remove(sensor)

        # Add new sensors
        for sensor_id, cfg in by_id.items():
            if sensor_id in to_add:
                _LOGGER.info("Adding new virtual energy sensor: %s", sensor_id)
                try:
                    self._create_virtual_energy_sensor(cfg)
                except Exception as err:
                    _LOGGER.error("Can't set up virtual energy sensor '%s': %s", sensor_id, err)
                    errors.append(reason_of(err, f"virtual energy sensor '{sensor_id}'"))

        # Update existing sensors
        for sensor_id, cfg in by_id.items():
            if sensor_id not in to_add:
                for sensor in self._virtual_energy_sensors:
                    if sensor.id == sensor_id:
                        # Update sensor properties
                        new_name = cfg.get("name")
                        if new_name and sensor.name != new_name:
                            _LOGGER.debug(
                                "Updating virtual energy sensor %s name: %s -> %s", sensor_id, sensor.name, new_name
                            )
                            sensor._name = new_name

                        # Update power_usage or flow_rate
                        sensor_type = cfg.get("sensor_type")
                        if sensor_type == "power":
                            new_power = cfg.get("power_usage")
                            if new_power and sensor._power_usage != new_power:
                                sensor._power_usage = new_power
                        elif sensor_type == "water":
                            new_flow = cfg.get("flow_rate")
                            if new_flow and sensor._flow_rate != new_flow:
                                sensor._flow_rate = new_flow

                        new_output_id = str(cfg.get("output_id") or "")
                        if new_output_id and new_output_id != sensor.output_id:
                            why = self._move_virtual_energy_sensor(sensor, new_output_id)
                            if why:
                                errors.append(Reason(f"virtual energy sensor '{sensor_id}': {why}"))

                        # Resend HA autodiscovery with updated info
                        area = cfg.get("area")
                        reload_output_id = cfg.get("output_id")
                        self._publish_virtual_energy_discovery(
                            sensor_id=sensor_id,
                            name=new_name,
                            sensor_type=sensor_type,
                            area=area,
                            output_id=reload_output_id,
                        )
                        break

        # Update internal config cache
        self._virtual_energy_sensor_configs = new_configs

        _LOGGER.info("Virtual energy sensors reload complete. Total: %d", len(self._virtual_energy_sensors))

        # Broadcast updated states
        await self._broadcast_virtual_energy_states()
        if errors:
            raise EntriesFailed(errors)

    def _move_virtual_energy_sensor(self, sensor: VirtualEnergySensor, output_id: str) -> str | None:
        """Make an existing sensor track another output, keeping what it counted; why not, if it cannot.

        Args:
            sensor: The sensor whose ``output_id`` changed in the config.
            output_id: The output it tracks from now on.
        """
        output = self._manager.outputs.get_output(output_id)
        if output is None:
            _LOGGER.error(
                "Virtual energy sensor %s: output '%s' not found, keeps tracking '%s'",
                sensor.id,
                output_id,
                sensor.output_id,
            )
            return f"output '{output_id}' not found, it still follows '{sensor.output_id}'"
        _LOGGER.info("Virtual energy sensor %s now tracks %s (was %s)", sensor.id, output_id, sensor.output_id)
        # Close the period counted on the old output before switching.
        sensor.stop_tracking()
        self._manager._event_bus.remove_event_listener(
            event_type="output",
            listener_id=f"virtual_energy_{sensor.id}",
        )
        sensor.rebind_output(lambda _old: output)
        self._manager._event_bus.add_event_listener(
            event_type="output",
            entity_id=output_id,
            listener_id=f"virtual_energy_{sensor.id}",
            target=lambda event, s=sensor: self._on_output_state_change(event, s),
        )
        if output.state == ON:
            sensor.start_tracking()
        return None

    def _create_virtual_energy_sensor(self, config: dict) -> None:
        """Create a single virtual energy sensor from config.

        Args:
            config: Sensor configuration dictionary

        Raises:
            ValueError: It cannot work; the text says why.
        """
        from boneio.components.sensor import VirtualEnergySensor
        from boneio.core.utils.util import sanitize_string
        from boneio.integration.homeassistant import ha_virtual_energy_sensor_availabilty_message

        name = config.get("name")
        output_id = config.get("output_id")
        sensor_type = config.get("sensor_type")

        if not name or not output_id or not sensor_type:
            raise NotApplied("name, output_id and sensor_type are required")

        # Get the output reference
        output = self._manager.outputs.get_output(output_id)
        if not output:
            raise NotApplied(f"output '{output_id}' not found", lacks=[output_id])

        # Generate ID if not provided
        sensor_id = config.get("id") or sanitize_string(name)
        area = config.get("area")

        # Get power_usage or flow_rate based on sensor_type
        power_usage = config.get("power_usage") if sensor_type == "power" else None
        flow_rate = config.get("flow_rate") if sensor_type == "water" else None

        if sensor_type == "power" and power_usage is None:
            raise NotApplied("power_usage is required for sensor_type 'power'")
        if sensor_type == "water" and flow_rate is None:
            raise NotApplied("flow_rate is required for sensor_type 'water'")

        # Create the sensor
        sensor = VirtualEnergySensor(
            id=sensor_id,
            name=name,
            output=output,
            message_bus=self._manager._message_bus,
            event_bus=self._manager._event_bus,
            loop=self._manager.loop,
            topic_prefix=self._manager._topic_prefix,
            sensor_type=sensor_type,
            power_usage=power_usage,
            flow_rate=flow_rate,
            area=area,
            state_manager=self._manager.state_manager,
            publishes=self._manager._config_helper.publish_own is not False,
        )
        self._virtual_energy_sensors.append(sensor)

        # Register event listener to track output state changes
        self._manager._event_bus.add_event_listener(
            event_type="output",
            entity_id=output_id,
            listener_id=f"virtual_energy_{sensor_id}",
            target=lambda event, s=sensor: self._on_output_state_change(event, s),
        )

        # Send HA autodiscovery
        self._publish_virtual_energy_discovery(
            sensor_id=sensor_id,
            name=name,
            sensor_type=sensor_type,
            area=area,
            output_id=output_id,
        )

        # Start tracking if output is already ON
        if output.state == ON:
            sensor.start_tracking()

        _LOGGER.info(
            "Configured virtual_energy_sensor: id=%s, name=%s, output=%s, type=%s",
            sensor_id,
            name,
            output_id,
            sensor_type,
        )

    def store_energy_totals(self) -> None:
        """Hand every virtual energy total, counted up to now, to the state file."""
        for sensor in self._virtual_energy_sensors:
            try:
                sensor.store_total()
            except Exception as e:
                _LOGGER.error("Could not store the total of virtual energy sensor %s: %s", sensor.id, e)

    async def _broadcast_virtual_energy_states(self) -> None:
        """Broadcast current state of all virtual energy sensors via WebSocket."""
        for sensor in self._virtual_energy_sensors:
            try:
                sensor._send_state()
            except Exception as e:
                _LOGGER.debug("Error broadcasting virtual energy sensor state %s: %s", sensor.id, e)

    def _publish_virtual_energy_discovery(
        self,
        sensor_id: str,
        name: str,
        sensor_type: str,
        area: str | None = None,
        output_id: str | None = None,
    ) -> None:
        """Publish HA autodiscovery for a virtual energy sensor pair.

        Args:
            sensor_id: Base sensor identifier.
            name: Human-readable sensor name.
            sensor_type: Either 'power' or 'water'.
            area: Optional area/room. Special value '_same_as_output_' uses
                the linked output's area and device block.
            output_id: Linked output ID (required when area='_same_as_output_').
        """
        from boneio.integration.homeassistant import ha_virtual_energy_sensor_availabilty_message

        cfg = self._manager._config_helper

        # Resolve "_same_as_output_" — use the output's area and device block
        output_discovery = None
        effective_area = area
        if area == "_same_as_output_" and output_id:
            output = self._manager.outputs.get_output(output_id)
            if output:
                output_area = getattr(output, "area", None)
                effective_area = output_area
                # Generate the output's HA discovery payload to extract device block
                from boneio.const import LED, LIGHT, SWITCH, VALVE
                from boneio.integration.homeassistant import (
                    ha_led_availabilty_message,
                    ha_light_availabilty_message,
                    ha_switch_availabilty_message,
                    ha_valve_availabilty_message,
                )

                _ha_funcs = {
                    LIGHT: ha_light_availabilty_message,
                    LED: ha_led_availabilty_message,
                    SWITCH: ha_switch_availabilty_message,
                    VALVE: ha_valve_availabilty_message,
                }
                ha_func = _ha_funcs.get(output.output_type, ha_switch_availabilty_message)
                output_discovery = ha_func(
                    id=output_id,
                    name=output.name if hasattr(output, "name") else output_id,
                    config_helper=cfg,
                    area=output_area,
                )
                _LOGGER.debug(
                    "VES %s: using output %s device block (area=%s)",
                    sensor_id,
                    output_id,
                    output_area,
                )
            else:
                _LOGGER.warning(
                    "VES %s: output %s not found for _same_as_output_, falling back to no area",
                    sensor_id,
                    output_id,
                )
                effective_area = None

        if sensor_type == "power":
            pairs = [
                (f"{sensor_id}_power", f"{name} Power", "W", "power", "measurement"),
                (f"{sensor_id}_energy", f"{name} Energy", "Wh", "energy", "total_increasing"),
            ]
        elif sensor_type == "water":
            pairs = [
                (f"{sensor_id}_flow", f"{name} Flow Rate", "L/h", "volume_flow_rate", "measurement"),
                (f"{sensor_id}_water", f"{name} Water", "L", "water", "total_increasing"),
            ]
        else:
            return

        for _id, _name, unit, dev_cls, state_cls in pairs:
            payload = ha_virtual_energy_sensor_availabilty_message(
                id=_id,
                name=_name,
                config_helper=cfg,
                unit_of_measurement=unit,
                device_class=dev_cls,
                state_class=state_cls,
                area=effective_area,
                output_discovery_payload=output_discovery,
            )
            self._manager.publish_ha_discovery(id=_id, ha_type=SENSOR, payload=payload)

    async def send_ha_autodiscovery(self) -> None:
        """Send Home Assistant autodiscovery for all sensors.

        Resends discovery messages for every sensor managed by this subsystem.
        """
        # Temperature sensors (I2C)
        for sensor in self._temp_sensors:
            payload = ha_sensor_temp_availabilty_message(
                id=sensor.id,
                name=sensor.name,
                config_helper=self._manager._config_helper,
                unit_of_measurement=getattr(sensor, "unit_of_measurement", "°C"),
            )
            self._manager.publish_ha_discovery(id=sensor.id, ha_type=SENSOR, payload=payload)

        # INA219 power sensors
        for ina in self._ina219_sensors:
            for sub in ina.sensors.values():
                payload = ha_sensor_ina_availabilty_message(
                    id=sub.id,
                    name=sub.name,
                    config_helper=self._manager._config_helper,
                    unit_of_measurement=sub.unit_of_measurement,
                    device_class=sub.device_class,
                )
                self._manager.publish_ha_discovery(id=sub.id, ha_type=SENSOR, payload=payload)

        # INA226 power sensors
        for ina in self._ina226_sensors:
            for sub in ina.sensors.values():
                payload = ha_sensor_ina_availabilty_message(
                    id=sub.id,
                    name=sub.name,
                    config_helper=self._manager._config_helper,
                    unit_of_measurement=sub.unit_of_measurement,
                    device_class=sub.device_class,
                )
                self._manager.publish_ha_discovery(id=sub.id, ha_type=SENSOR, payload=payload)

        # Dallas 1-Wire sensors
        for sensor in self._dallas_sensors:
            if not sensor.show_in_ha:
                continue
            payload = ha_sensor_temp_availabilty_message(
                id=sensor.id,
                name=sensor.name,
                config_helper=self._manager._config_helper,
                unit_of_measurement=getattr(sensor, "unit_of_measurement", "°C"),
                area=sensor.area,
            )
            self._manager.publish_ha_discovery(id=sensor.id, ha_type=SENSOR, payload=payload)

        # ADC sensors
        for sensor in self._adc_sensors:
            if not sensor.show_in_ha:
                continue
            payload = ha_adc_sensor_availabilty_message(
                id=sensor.id,
                name=sensor.name,
                config_helper=self._manager._config_helper,
                area=sensor.area,
            )
            self._manager.publish_ha_discovery(id=sensor.id, ha_type=SENSOR, payload=payload)

        # System sensors
        from boneio.integration.homeassistant import ha_sensor_system_availabilty_message

        _icon_map = {
            "disk_usage": "mdi:harddisk",
            "emmc_usage": "mdi:harddisk",
            "sd_card_usage": "mdi:micro-sd",
            "memory_usage": "mdi:memory",
            "cpu_usage": "mdi:cpu-64-bit",
        }
        for sensor in self._system_sensors:
            payload = ha_sensor_system_availabilty_message(
                id=sensor.id,
                name=sensor.name,
                config_helper=self._manager._config_helper,
                unit_of_measurement="%",
                icon=_icon_map.get(sensor.id, "mdi:harddisk"),
            )
            self._manager.publish_ha_discovery(id=sensor.id, ha_type=SENSOR, payload=payload)

        # Sun sensors — their own table; the loop above assumes a percentage
        # and a disk icon, which is right for exactly none of them.
        self._publish_sun_discovery()

        # Virtual energy sensors
        for sensor in self._virtual_energy_sensors:
            self._announce_energy(sensor)

    def announce_energy_of(self, output_id: str) -> None:
        """Announce again the energy sensors of an output that follow its area (``_same_as_output_``)."""
        for sensor in self._virtual_energy_sensors:
            if sensor.output_id == output_id and getattr(sensor, "area", None) == "_same_as_output_":
                self._announce_energy(sensor)

    def _announce_energy(self, sensor: Any) -> None:
        self._publish_virtual_energy_discovery(
            sensor_id=sensor.id,
            name=sensor.name,
            sensor_type=sensor._sensor_type,
            area=getattr(sensor, "area", None),
            output_id=sensor.output_id,
        )
