# Midea air conditioner over the local network (msmart-ng) - the part of the
# plugin that does not need Domoticz, so it can be tested on its own.
import asyncio
import logging
import queue
import re
import threading

from msmart.device import AirConditioner as AC

REQUEST_TIMEOUT = 30  # seconds for one poll or command (connect + retries)

# Do not change unit numbers - they identify existing devices in Domoticz
UNIT_POWER      = 1
UNIT_MODE       = 2
UNIT_SETPOINT   = 3
UNIT_FAN        = 4
UNIT_SWING      = 5
UNIT_INDOOR     = 6
UNIT_OUTDOOR    = 7
UNIT_ECO        = 8
UNIT_TURBO      = 9
UNIT_DISPLAY    = 10
UNIT_FILTER     = 11
UNIT_FAN_RPM    = 12
UNIT_COMPRESSOR = 13
UNIT_COIL       = 14
UNIT_ENERGY     = 15

# Extra data (plugin parameter Mode5): group data requests most units answer, but not all -
# an unit that does not answer them would time out every poll, so they are off by default
EXTRA_OFF = "Off"
EXTRA_RUNNING = "Running"          # indoor fan speed, compressor frequency, indoor coil temperature
EXTRA_ENERGY_BCD = "EnergyBCD"     # ... and power / energy, decoded as BCD
EXTRA_ENERGY_BINARY = "EnergyBinary"  # ... and power / energy, binary, energy in 0.1 kWh
EXTRA_ENERGY_BINARY_001 = "EnergyBinary001"  # ... binary, energy in 0.01 kWh (midea_ac_lan method 12)
# (msmart-ng format, factor for its energy value): msmart-ng decodes binary energy only in 0.1 kWh
ENERGY_FORMATS = {EXTRA_ENERGY_BCD: (AC.EnergyDataFormat.BCD, 1),
                  EXTRA_ENERGY_BINARY: (AC.EnergyDataFormat.BINARY, 1),
                  EXTRA_ENERGY_BINARY_001: (AC.EnergyDataFormat.BINARY, 0.1)}

# Selector levels are fixed, so a level in Domoticz history always means the same thing
MODE_LEVELS = {AC.OperationalMode.AUTO: 10, AC.OperationalMode.COOL: 20, AC.OperationalMode.DRY: 30,
               AC.OperationalMode.HEAT: 40, AC.OperationalMode.FAN_ONLY: 50}
LEVEL_MODES = {level: mode for mode, level in MODE_LEVELS.items()}

FAN_LEVELS = {AC.FanSpeed.AUTO: 10, AC.FanSpeed.SILENT: 20, AC.FanSpeed.LOW: 30, AC.FanSpeed.MEDIUM: 40,
              AC.FanSpeed.HIGH: 50, AC.FanSpeed.MAX: 60}
LEVEL_FANS = {level: speed for speed, level in FAN_LEVELS.items()}

SWING_LEVELS = {AC.SwingMode.OFF: 10, AC.SwingMode.VERTICAL: 20, AC.SwingMode.HORIZONTAL: 30,
                AC.SwingMode.BOTH: 40}
LEVEL_SWINGS = {level: swing for swing, level in SWING_LEVELS.items()}


def selector(names):
    """Options of a selector switch; level 0 ("Off") is hidden, the rest are 10, 20, ..."""
    names = ["Off"] + names
    return {"LevelActions": "|" * (len(names) - 1), "LevelNames": "|".join(names),
            "LevelOffHidden": "true", "SelectorStyle": "1"}


# Devices are created the first time the air conditioner reports a value for them
DEVICES = {
    UNIT_POWER:     {"Name": "Power", "TypeName": "Switch", "Image": 16, "Used": 1},
    UNIT_MODE:      {"Name": "Mode", "TypeName": "Selector Switch", "Image": 16, "Used": 1,
                     "Options": selector(["Auto", "Cool", "Dry", "Heat", "Fan"])},
    UNIT_SETPOINT:  {"Name": "Setpoint", "Type": 242, "Subtype": 1, "Used": 1,
                     "Options": {"ValueStep": "0.5", "ValueMin": "16", "ValueMax": "30", "ValueUnit": "°C"}},
    UNIT_FAN:       {"Name": "Fan", "TypeName": "Selector Switch", "Image": 7, "Used": 1,
                     "Options": selector(["Auto", "Silent", "Low", "Medium", "High", "Max"])},
    UNIT_SWING:     {"Name": "Swing", "TypeName": "Selector Switch", "Image": 7,
                     "Options": selector(["Off", "Vertical", "Horizontal", "Both"])},
    UNIT_INDOOR:    {"Name": "Indoor temperature", "TypeName": "Temperature", "Used": 1},
    UNIT_OUTDOOR:   {"Name": "Outdoor temperature", "TypeName": "Temperature"},
    UNIT_ECO:       {"Name": "Eco", "TypeName": "Switch", "Image": 9},
    UNIT_TURBO:     {"Name": "Turbo", "TypeName": "Switch", "Image": 9},
    UNIT_DISPLAY:   {"Name": "Display", "TypeName": "Switch"},
    UNIT_FILTER:    {"Name": "Filter", "TypeName": "Alert"},
    UNIT_FAN_RPM:   {"Name": "Fan speed", "TypeName": "Custom", "Image": 7, "Options": {"Custom": "1;rpm"}},
    UNIT_COMPRESSOR: {"Name": "Compressor", "TypeName": "Custom", "Options": {"Custom": "1;Hz"}},
    UNIT_COIL:      {"Name": "Indoor coil temperature", "TypeName": "Temperature"},
    UNIT_ENERGY:    {"Name": "Energy", "TypeName": "kWh", "Used": 1, "Options": {"EnergyMeterMode": "0"}},
}

# Units which show a value read on every poll - updated always, so Domoticz does not mark them as timed out
SENSOR_UNITS = (UNIT_INDOOR, UNIT_OUTDOOR, UNIT_FAN_RPM, UNIT_COMPRESSOR, UNIT_COIL, UNIT_ENERGY)


def on_off(enabled):
    return (1, "On") if enabled else (0, "Off")


def level_value(level):
    return (1 if level else 0), str(level)


def fan_level(speed):
    """Selector level of a fan speed; units with custom fan speed also report 1-100 % and 101."""
    if speed in FAN_LEVELS:
        return FAN_LEVELS[speed]
    speed = int(speed)
    if speed > 100:
        return FAN_LEVELS[AC.FanSpeed.AUTO]
    for preset in (AC.FanSpeed.SILENT, AC.FanSpeed.LOW, AC.FanSpeed.MEDIUM, AC.FanSpeed.HIGH):
        if speed <= preset:
            return FAN_LEVELS[preset]
    return FAN_LEVELS[AC.FanSpeed.MAX]


def device_values(ac, capabilities, energy_format=None):
    """{unit: (nValue, sValue)} for the current state. Optional features need known capabilities,
    extra data (fan speed, compressor, coil, energy) is None unless requested from the unit."""
    values = {UNIT_POWER: on_off(ac.power_state)}

    mode = ac.operational_mode
    if mode == AC.OperationalMode.SMART_DRY:
        mode = AC.OperationalMode.DRY
    if mode in MODE_LEVELS:
        values[UNIT_MODE] = level_value(MODE_LEVELS[mode])

    if ac.target_temperature is not None:
        values[UNIT_SETPOINT] = (0, "%.1f" % ac.target_temperature)
    if ac.fan_speed is not None:
        values[UNIT_FAN] = level_value(fan_level(ac.fan_speed))
    if ac.indoor_temperature is not None:
        values[UNIT_INDOOR] = (0, "%.1f" % ac.indoor_temperature)
    # The outdoor unit reports nothing while the air conditioner is off
    if ac.outdoor_temperature is not None:
        values[UNIT_OUTDOOR] = (0, "%.1f" % ac.outdoor_temperature)

    if ac.indoor_fan_speed is not None:
        values[UNIT_FAN_RPM] = (0, str(ac.indoor_fan_speed))
    if ac.compressor_frequency is not None:
        values[UNIT_COMPRESSOR] = (0, str(ac.compressor_frequency))
    if ac.indoor_coil_temperature is not None:
        values[UNIT_COIL] = (0, "%.1f" % ac.indoor_coil_temperature)
    if energy_format is not None:
        data_format, factor = energy_format
        power = ac.get_real_time_power_usage(data_format)
        energy = ac.get_total_energy_usage(data_format)
        # The unit reports zeros (msmart-ng: None) until it has energy data
        if power is not None and energy is not None:
            values[UNIT_ENERGY] = (0, "%.1f;%d" % (power, round(energy * factor * 1000)))

    if not capabilities:
        return values
    if len(ac.supported_swing_modes) > 1 and ac.swing_mode in SWING_LEVELS:
        values[UNIT_SWING] = level_value(SWING_LEVELS[ac.swing_mode])
    if ac.supports_eco:
        values[UNIT_ECO] = on_off(ac.eco)
    if ac.supports_turbo:
        values[UNIT_TURBO] = on_off(ac.turbo)
    if ac.supports_display_control:
        values[UNIT_DISPLAY] = on_off(ac.display_on)
    if ac.supports_filter_reminder:
        values[UNIT_FILTER] = (3, "Clean filter") if ac.filter_alert else (1, "OK")
    return values


class Connection:
    """One air conditioner. All methods are coroutines run by the Worker's event loop."""

    def __init__(self, ip, port, device_id, token=None, key=None, extra=EXTRA_OFF):
        self.ac = AC(ip=ip, port=port, device_id=device_id)
        self.token = token or None
        self.key = key or None
        # Group 1: compressor and refrigerant circuit, group 2: indoor fan, group 4: energy
        running = extra == EXTRA_RUNNING or extra in ENERGY_FORMATS
        self.ac.enable_group1_data_requests = running
        self.ac.enable_group2_data_requests = running
        self.energy_format = ENERGY_FORMATS.get(extra)
        # Units often answer group 4 without announcing it in capabilities - request it when asked
        self.ac.enable_energy_usage_requests = self.energy_format is not None
        self.authenticated = False
        self.capabilities = False

    async def prepare(self):
        # V3 devices: msmart-ng re-authenticates on its own after the first success (every 12 h)
        if self.token and self.key and not self.authenticated:
            await self.ac.authenticate(self.token, self.key)
            self.authenticated = True
        if not self.capabilities:
            await self.ac.get_capabilities()
            self.capabilities = self.ac.online

    async def close(self):
        """Close the connection after every request. The unit closes an idle connection within
        seconds, but the event loop runs only during a request, so nobody would notice: the socket
        stays in CLOSE_WAIT and the next request is lost on the dead connection. msmart-ng
        reconnects and authenticates again with the stored token and key on the next request."""
        self.ac._lan._disconnect()
        # transport.close() closes the socket in a callback of the event loop
        await asyncio.sleep(0)
        await asyncio.sleep(0)

    async def refresh(self):
        await self.prepare()
        await self.ac.refresh()
        if not self.ac.online:
            raise RuntimeError("no response from %s" % self.ac.ip)

    async def command(self, unit, command, level):
        # apply() sends the whole state, so start from the current one - the remote
        # or the phone app may have changed it since the last poll
        await self.refresh()
        ac = self.ac
        on = str(command).upper() == "ON"
        level = int(level) if unit != UNIT_SETPOINT else float(level)

        if unit == UNIT_POWER:
            ac.power_state = on
        elif unit == UNIT_MODE and level in LEVEL_MODES:
            ac.operational_mode = LEVEL_MODES[level]
        elif unit == UNIT_SETPOINT:
            temperature = round(level * 2) / 2
            ac.target_temperature = min(max(temperature, ac.min_target_temperature), ac.max_target_temperature)
        elif unit == UNIT_FAN and level in LEVEL_FANS:
            ac.fan_speed = LEVEL_FANS[level]
        elif unit == UNIT_SWING and level in LEVEL_SWINGS:
            ac.swing_mode = LEVEL_SWINGS[level]
        elif unit == UNIT_ECO:
            ac.eco = on
            if on:
                ac.turbo = False
        elif unit == UNIT_TURBO:
            ac.turbo = on
            if on:
                ac.eco = False
        elif unit == UNIT_DISPLAY:
            # The display has only a toggle command
            if ac.display_on != on:
                await ac.toggle_display()
            return
        else:
            raise ValueError("unsupported command for unit %d: '%s', level %s" % (unit, command, level))
        await ac.apply()


class Worker:
    """Runs the connection in its own thread with its own asyncio event loop.

    on_state(values) gets device_values() after every successful poll or command,
    on_error(request, error) every failure; request is "status" for a poll.
    """

    def __init__(self, connection, on_state, on_error):
        self.connection = connection
        self.on_state = on_state
        self.on_error = on_error
        self.queue = queue.Queue()
        self.thread = threading.Thread(name="MideaACWorker", target=self.run)

    def start(self):
        self.thread.start()

    def poll(self):
        self.queue.put(("status",))

    def command(self, unit, command, level):
        self.queue.put(("command", unit, command, level))

    def pending(self):
        return self.queue.unfinished_tasks

    def stop(self):
        # Drop pending requests and wait for the running one: Domoticz aborts
        # if a plugin thread is still alive when onStop returns
        while True:
            try:
                self.queue.get_nowait()
                self.queue.task_done()
            except queue.Empty:
                break
        self.queue.put(None)
        if self.thread.is_alive():
            self.thread.join()

    def run(self):
        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)
        try:
            while True:
                request = self.queue.get()
                try:
                    if request is None:
                        break
                    self.handle(loop, request)
                finally:
                    self.queue.task_done()
        finally:
            loop.close()

    def handle(self, loop, request):
        connection = self.connection
        try:
            if request[0] == "status":
                coro = connection.refresh()
            else:
                coro = connection.command(*request[1:])
            loop.run_until_complete(asyncio.wait_for(coro, REQUEST_TIMEOUT))
        except Exception as e:
            self.on_error("status" if request[0] == "status" else request[1:], describe(e))
            return
        finally:
            try:
                loop.run_until_complete(connection.close())
            except Exception:
                pass
        self.on_state(device_values(connection.ac, connection.capabilities, connection.energy_format))


def describe(error):
    text = str(error) or type(error).__name__
    if isinstance(error, (asyncio.TimeoutError, TimeoutError)) and text == type(error).__name__:
        return "timeout"
    return text


class LogHandler(logging.Handler):
    """Passes msmart-ng log records to Domoticz; the session key is never written."""

    SECRET = re.compile(r"(Local key: )[0-9a-fA-F]+")

    def __init__(self, debug, log):
        super().__init__()
        self.debug = debug
        self.log = log

    def emit(self, record):
        try:
            text = self.SECRET.sub(r"\1***", record.getMessage())
        except Exception:
            return
        # Timeouts of an unplugged unit are reported once by the plugin itself
        (self.log if record.levelno >= logging.ERROR else self.debug)("msmart: " + text)
