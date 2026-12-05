"""Tests of the plugin with a fake Domoticz module and a fake air conditioner.

The fake air conditioner is msmart-ng's AirConditioner with the network replaced,
so the plugin is tested against the real enums and properties of msmart-ng.

    pip install msmart-ng
    python -m unittest discover -s tests -v
"""
import logging
import os
import sys
import types
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from msmart.device import AirConditioner as AC  # noqa: E402


class FakeDomoticz(types.ModuleType):
    """The part of the Domoticz module used by the plugin."""

    def __init__(self):
        super().__init__("Domoticz")
        self.devices = {}
        self.log = []

    def reset(self):
        self.devices.clear()
        self.log.clear()

    def Debugging(self, level):
        pass

    def Heartbeat(self, seconds):
        pass

    def Debug(self, text):
        self.log.append(("Debug", text))

    def Log(self, text):
        self.log.append(("Log", text))

    def Error(self, text):
        self.log.append(("Error", text))

    def Device(self, **kwargs):
        return FakeDevice(self.devices, **kwargs)

    def messages(self, level):
        return [text for lvl, text in self.log if lvl == level]


class FakeDevice:
    def __init__(self, devices, Unit, Name, **options):
        self.devices = devices
        self.Unit = Unit
        self.ID = Unit
        self.Name = Name
        self.options = options
        self.Options = options.get("Options", {})
        self.nValue = 0
        self.sValue = ""
        self.LastLevel = 0
        self.updates = 0

    def Create(self):
        self.devices[self.Unit] = self

    def Update(self, nValue, sValue, **kwargs):
        self.nValue = nValue
        self.sValue = sValue
        self.updates += 1


Domoticz = FakeDomoticz()
sys.modules["Domoticz"] = Domoticz

import mideaac  # noqa: E402
import plugin  # noqa: E402

CAPABILITIES = (AC.Capability.CUSTOM_FAN_SPEED, AC.Capability.ECO, AC.Capability.TURBO,
                AC.Capability.DISPLAY_CONTROL, AC.Capability.FILTER_REMINDER)


class FakeAC(AC):
    """AirConditioner whose 'device' is the dict self.remote instead of the network."""

    instances = []
    configure = None  # test hook called with every new instance, before the first poll

    def __init__(self, **kwargs):
        super().__init__(**kwargs)
        # State reported by msmart-ng query of a Sinclair unit (Midea module, protocol V3)
        self.remote = {"power": False, "mode": AC.OperationalMode.AUTO, "target": 23.0, "fan": 101,
                       "swing": AC.SwingMode.BOTH, "eco": False, "turbo": False, "display": True,
                       "indoor": 22.3, "outdoor": None, "filter": False, "error": 0,
                       # Group data read from the Sinclair unit running as a fan (2026-12-05);
                       # energy group 4: payload 00007b37 ... 0000c8 is not valid BCD
                       "fan_rpm": 776, "compressor": 0, "coil": 24.5,
                       "energy": {AC.EnergyDataFormat.BCD: 81.37, AC.EnergyDataFormat.BINARY: 3154.3},
                       "watts": {AC.EnergyDataFormat.BCD: 12.8, AC.EnergyDataFormat.BINARY: 20.0}}
        self.answers = True              # does the unit answer at all
        self.answers_capabilities = True
        self.auth_error = None
        self.calls = []
        FakeAC.instances.append(self)
        if FakeAC.configure:
            FakeAC.configure(self)

    async def authenticate(self, token, key):
        self.calls.append(("authenticate", token, key))
        if self.auth_error:
            raise self.auth_error

    async def get_capabilities(self):
        self.calls.append(("get_capabilities",))
        self._online = self.answers and self.answers_capabilities
        if not self._online:
            return
        for capability in CAPABILITIES:
            self._capabilities.set(capability)
        self._supported_swing_modes = [AC.SwingMode.OFF, AC.SwingMode.HORIZONTAL, AC.SwingMode.VERTICAL,
                                       AC.SwingMode.BOTH]

    async def refresh(self):
        self.calls.append(("refresh",))
        self._online = self.answers
        if not self.answers:
            return
        r = self.remote
        self._power_state = r["power"]
        self._operational_mode = r["mode"]
        self._target_temperature = r["target"]
        self._fan_speed = r["fan"]
        self._swing_mode = r["swing"]
        self._eco = r["eco"]
        self._turbo = r["turbo"]
        self._display_on = r["display"]
        self._indoor_temperature = r["indoor"]
        self._outdoor_temperature = r["outdoor"]
        self._filter_alert = r["filter"]
        self._error_code = r["error"]
        # Group data come only when requested, like in msmart-ng refresh()
        if self._request_group1_data:
            self._compressor_frequency = r["compressor"]
            self._indoor_coil_temperature = r["coil"]
        if self._request_group2_data:
            self._indoor_fan_speed = r["fan_rpm"]
        if self._request_group4_data:
            self._total_energy_usage = dict(r["energy"])
            self._real_time_power_usage = dict(r["watts"])

    async def apply(self):
        self.calls.append(("apply",))
        self.remote.update(power=self._power_state, mode=self._operational_mode, target=self._target_temperature,
                           fan=self._fan_speed, swing=self._swing_mode, eco=self._eco, turbo=self._turbo)

    async def toggle_display(self):
        self.calls.append(("toggle_display",))
        self.remote["display"] = not self.remote["display"]
        await self.refresh()


PARAMETERS = {"Address": "192.168.1.50", "Port": "6444", "Mode1": "123456789012345",
              "Mode2": "aa" * 64, "Mode3": "bb" * 32, "Mode4": "30", "Mode5": "Off", "Mode6": "Normal",
              "HomeFolder": "/etc/domoticz/plugins/Domoticz-MideaAC/"}


class PluginTest(unittest.TestCase):

    def setUp(self):
        Domoticz.reset()
        FakeAC.instances.clear()
        FakeAC.configure = None
        self.factory = mock.patch.object(mideaac, "AC", FakeAC)
        self.factory.start()
        plugin.Parameters = dict(PARAMETERS)
        plugin.Devices = Domoticz.devices
        self.p = plugin.BasePlugin()

    def tearDown(self):
        self.p.onStop()
        self.factory.stop()

    def start(self, **parameters):
        plugin.Parameters.update(parameters)
        self.p.onStart()
        self.wait()
        return FakeAC.instances[-1]

    def wait(self):
        self.p.worker.queue.join()

    def poll(self):
        self.p.nextPoll = plugin.datetime.datetime.now()
        self.p.onHeartbeat()
        self.wait()

    def command(self, unit, command, level=0):
        self.p.onCommand(unit, command, level, None)
        self.wait()

    def value(self, unit):
        device = Domoticz.devices[unit]
        return device.nValue, device.sValue

    # --- status ---

    def test_first_status_creates_devices(self):
        self.start()
        self.assertEqual(self.value(mideaac.UNIT_POWER), (0, "Off"))
        self.assertEqual(self.value(mideaac.UNIT_MODE), (1, "10"))         # Auto
        self.assertEqual(self.value(mideaac.UNIT_SETPOINT), (0, "23.0"))
        self.assertEqual(self.value(mideaac.UNIT_FAN), (1, "10"))          # 101 = Auto
        self.assertEqual(self.value(mideaac.UNIT_SWING), (1, "40"))        # Both
        self.assertEqual(self.value(mideaac.UNIT_INDOOR), (0, "22.3"))
        self.assertEqual(self.value(mideaac.UNIT_ECO), (0, "Off"))
        self.assertEqual(self.value(mideaac.UNIT_TURBO), (0, "Off"))
        self.assertEqual(self.value(mideaac.UNIT_DISPLAY), (1, "On"))
        self.assertEqual(self.value(mideaac.UNIT_FILTER), (1, "OK"))
        # The outdoor unit reports nothing while off - no device yet
        self.assertNotIn(mideaac.UNIT_OUTDOOR, Domoticz.devices)
        self.assertEqual(Domoticz.messages("Error"), [])

    def test_outdoor_temperature_appears_when_running(self):
        ac = self.start()
        ac.remote.update(power=True, outdoor=8.5)
        self.poll()
        self.assertEqual(self.value(mideaac.UNIT_OUTDOOR), (0, "8.5"))

    def test_sensors_are_updated_on_every_poll_switches_only_on_change(self):
        self.start()
        self.poll()
        self.poll()
        self.assertEqual(Domoticz.devices[mideaac.UNIT_INDOOR].updates, 3)
        self.assertEqual(Domoticz.devices[mideaac.UNIT_POWER].updates, 1)

    def test_device_options(self):
        self.start()
        mode = Domoticz.devices[mideaac.UNIT_MODE]
        self.assertEqual(mode.Options["LevelNames"], "Off|Auto|Cool|Dry|Heat|Fan")
        self.assertEqual(mode.Options["LevelActions"], "|||||")
        setpoint = Domoticz.devices[mideaac.UNIT_SETPOINT]
        self.assertEqual((setpoint.options["Type"], setpoint.options["Subtype"]), (242, 1))

    def test_connection_closed_after_every_request(self):
        protocols = []

        def connected(ac):
            # A connection as msmart-ng leaves it after a request
            protocols.append(mock.Mock())
            ac._lan._protocol = protocols[-1]
        FakeAC.configure = connected
        ac = self.start()
        protocols[0].disconnect.assert_called_once_with()
        self.assertIsNone(ac._lan._protocol)
        connected(ac)
        self.command(mideaac.UNIT_POWER, "On")
        protocols[1].disconnect.assert_called_once_with()
        self.assertEqual(self.value(mideaac.UNIT_POWER), (1, "On"))

    def test_connection_closed_after_failed_request(self):
        protocol = mock.Mock()

        def unreachable(ac):
            ac.answers = False
            ac._lan._protocol = protocol
        FakeAC.configure = unreachable
        self.start()
        protocol.disconnect.assert_called_once_with()

    def test_no_extra_data_by_default(self):
        ac = self.start()
        self.assertFalse(ac.enable_group1_data_requests)
        self.assertFalse(ac.enable_group2_data_requests)
        self.assertFalse(ac.enable_energy_usage_requests)
        for unit in (mideaac.UNIT_FAN_RPM, mideaac.UNIT_COMPRESSOR, mideaac.UNIT_COIL, mideaac.UNIT_ENERGY):
            self.assertNotIn(unit, Domoticz.devices)

    def test_missing_extra_data_parameter_is_off(self):
        del plugin.Parameters["Mode5"]
        ac = self.start()
        self.assertFalse(ac.enable_group1_data_requests)

    def test_extra_data_running(self):
        ac = self.start(Mode5="Running")
        self.assertFalse(ac.enable_energy_usage_requests)
        self.assertEqual(self.value(mideaac.UNIT_FAN_RPM), (0, "776"))
        self.assertEqual(self.value(mideaac.UNIT_COMPRESSOR), (0, "0"))
        self.assertEqual(self.value(mideaac.UNIT_COIL), (0, "24.5"))
        self.assertNotIn(mideaac.UNIT_ENERGY, Domoticz.devices)
        rpm = Domoticz.devices[mideaac.UNIT_FAN_RPM]
        self.assertEqual((rpm.options["TypeName"], rpm.Options["Custom"]), ("Custom", "1;rpm"))
        # Sensors - updated on every poll
        self.poll()
        self.assertEqual(Domoticz.devices[mideaac.UNIT_COMPRESSOR].updates, 2)

    def test_energy_binary(self):
        ac = self.start(Mode5="EnergyBinary")
        self.assertTrue(ac.enable_energy_usage_requests)
        self.assertEqual(self.value(mideaac.UNIT_ENERGY), (0, "20.0;3154300"))   # W;Wh
        energy = Domoticz.devices[mideaac.UNIT_ENERGY]
        self.assertEqual((energy.options["TypeName"], energy.Options["EnergyMeterMode"]), ("kWh", "0"))
        self.assertEqual(self.value(mideaac.UNIT_FAN_RPM), (0, "776"))

    def test_energy_binary_in_hundredths(self):
        # Sinclair: 12 counter steps for 129 Wh measured from the power (2026-12-05)
        self.start(Mode5="EnergyBinary001")
        self.assertEqual(self.value(mideaac.UNIT_ENERGY), (0, "20.0;315430"))

    def test_energy_bcd(self):
        self.start(Mode5="EnergyBCD")
        self.assertEqual(self.value(mideaac.UNIT_ENERGY), (0, "12.8;81370"))

    def test_no_energy_device_without_energy_data(self):
        def no_data(ac):
            ac.remote["energy"] = ac.remote["watts"] = {f: None for f in AC.EnergyDataFormat}
        FakeAC.configure = no_data
        self.start(Mode5="EnergyBinary")
        self.assertNotIn(mideaac.UNIT_ENERGY, Domoticz.devices)
        self.assertIn(mideaac.UNIT_FAN_RPM, Domoticz.devices)

    def test_authenticates_once_with_token_and_key(self):
        ac = self.start()
        self.poll()
        self.assertEqual([c for c in ac.calls if c[0] == "authenticate"],
                         [("authenticate", "aa" * 64, "bb" * 32)])

    def test_no_authentication_without_token(self):
        ac = self.start(Mode2="", Mode3="")
        self.assertFalse([c for c in ac.calls if c[0] == "authenticate"])
        self.assertIn(mideaac.UNIT_POWER, Domoticz.devices)

    def test_authentication_error_is_retried_on_next_poll(self):
        FakeAC.configure = lambda ac: setattr(ac, "auth_error", RuntimeError("Authentication failed"))
        self.start()
        self.assertEqual(Domoticz.messages("Error"), ["Request status failed: Authentication failed"])
        self.assertNotIn(mideaac.UNIT_POWER, Domoticz.devices)
        FakeAC.instances[-1].auth_error = None
        self.poll()
        self.assertIn(mideaac.UNIT_POWER, Domoticz.devices)
        self.assertIn("Air conditioner responds again", Domoticz.messages("Log"))

    def test_capabilities_retried_until_known(self):
        FakeAC.configure = lambda ac: setattr(ac, "answers_capabilities", False)
        ac = self.start()
        self.assertIn(mideaac.UNIT_POWER, Domoticz.devices)
        self.assertNotIn(mideaac.UNIT_ECO, Domoticz.devices)
        self.assertNotIn(mideaac.UNIT_SWING, Domoticz.devices)
        ac.answers_capabilities = True
        self.poll()
        self.assertIn(mideaac.UNIT_ECO, Domoticz.devices)
        self.poll()
        self.assertEqual(len([c for c in ac.calls if c[0] == "get_capabilities"]), 2)

    def test_unreachable_unit_logs_one_error(self):
        ac = self.start()
        ac.answers = False
        self.poll()
        self.poll()
        self.assertEqual(Domoticz.messages("Error"), ["Request status failed: no response from 192.168.1.50"])
        ac.answers = True
        self.poll()
        self.assertEqual(Domoticz.messages("Log").count("Air conditioner responds again"), 1)

    def test_error_code_logged_on_change(self):
        ac = self.start()
        ac.remote["error"] = 5
        self.poll()
        self.poll()
        ac.remote["error"] = 0
        self.poll()
        self.assertEqual(Domoticz.messages("Error"), ["Air conditioner reports error code 5"])
        self.assertIn("Air conditioner error code cleared", Domoticz.messages("Log"))

    def test_no_poll_while_previous_one_is_pending(self):
        self.start()
        self.p.nextPoll = plugin.datetime.datetime.now()
        with mock.patch.object(self.p.worker, "pending", return_value=1), \
                mock.patch.object(self.p.worker, "poll") as poll:
            self.p.onHeartbeat()
        poll.assert_not_called()

    # --- commands ---

    def test_heat_to_setpoint(self):
        ac = self.start()
        self.command(mideaac.UNIT_MODE, "Set Level", 40)
        self.command(mideaac.UNIT_SETPOINT, "Set Level", 21.3)
        self.command(mideaac.UNIT_POWER, "On")
        self.assertEqual((ac.remote["power"], ac.remote["mode"], ac.remote["target"]),
                         (True, AC.OperationalMode.HEAT, 21.5))
        self.assertEqual(self.value(mideaac.UNIT_POWER), (1, "On"))
        self.assertEqual(self.value(mideaac.UNIT_MODE), (1, "40"))
        self.assertEqual(self.value(mideaac.UNIT_SETPOINT), (0, "21.5"))

    def test_setpoint_clamped_to_device_range(self):
        ac = self.start()
        self.command(mideaac.UNIT_SETPOINT, "Set Level", 35)
        self.assertEqual(ac.remote["target"], 30)
        self.command(mideaac.UNIT_SETPOINT, "Set Level", 10)
        self.assertEqual(ac.remote["target"], 16)

    def test_command_keeps_changes_made_by_remote_control(self):
        ac = self.start()
        ac.remote["fan"] = AC.FanSpeed.HIGH     # someone used the remote after the last poll
        self.command(mideaac.UNIT_POWER, "On")
        self.assertEqual(ac.remote["fan"], AC.FanSpeed.HIGH)
        self.assertEqual(ac.calls[-2:], [("refresh",), ("apply",)])

    def test_fan_and_swing(self):
        ac = self.start()
        self.command(mideaac.UNIT_FAN, "Set Level", 20)
        self.command(mideaac.UNIT_SWING, "Set Level", 10)
        self.assertEqual((ac.remote["fan"], ac.remote["swing"]), (AC.FanSpeed.SILENT, AC.SwingMode.OFF))
        self.assertEqual(self.value(mideaac.UNIT_FAN), (1, "20"))
        self.assertEqual(self.value(mideaac.UNIT_SWING), (1, "10"))

    def test_eco_and_turbo_exclude_each_other(self):
        ac = self.start()
        self.command(mideaac.UNIT_TURBO, "On")
        self.command(mideaac.UNIT_ECO, "On")
        self.assertEqual((ac.remote["eco"], ac.remote["turbo"]), (True, False))
        self.command(mideaac.UNIT_TURBO, "On")
        self.assertEqual((ac.remote["eco"], ac.remote["turbo"]), (False, True))

    def test_display_toggled_only_when_different(self):
        ac = self.start()
        self.command(mideaac.UNIT_DISPLAY, "On")
        self.assertNotIn(("toggle_display",), ac.calls)
        self.command(mideaac.UNIT_DISPLAY, "Off")
        self.assertEqual(ac.calls.count(("toggle_display",)), 1)
        self.assertFalse(ac.remote["display"])
        self.assertEqual(self.value(mideaac.UNIT_DISPLAY), (0, "Off"))
        self.assertNotIn(("apply",), ac.calls)

    def test_command_to_unreachable_unit_is_reported(self):
        ac = self.start()
        ac.answers = False
        self.command(mideaac.UNIT_POWER, "On")
        self.assertFalse(ac.remote["power"])
        self.assertEqual(len(Domoticz.messages("Error")), 1)
        self.assertIn("no response", Domoticz.messages("Error")[0])

    def test_unknown_level_is_rejected(self):
        ac = self.start()
        self.command(mideaac.UNIT_MODE, "Set Level", 70)
        self.assertNotIn(("apply",), ac.calls)
        self.assertIn("unsupported command", Domoticz.messages("Error")[0])

    # --- secrets ---

    def test_token_and_key_not_logged_in_debug(self):
        self.start(Mode6="Debug")
        logged = " ".join(text for _, text in Domoticz.log)
        self.assertNotIn("aa" * 64, logged)
        self.assertNotIn("bb" * 32, logged)
        self.assertIn("'Address':'192.168.1.50'", logged)


class HelpersTest(unittest.TestCase):

    def test_fan_level(self):
        f = mideaac.fan_level
        self.assertEqual([f(AC.FanSpeed.AUTO), f(101), f(AC.FanSpeed.SILENT), f(30), f(AC.FanSpeed.MEDIUM),
                          f(75), f(AC.FanSpeed.MAX), f(90)],
                         [10, 10, 20, 30, 40, 50, 60, 60])

    def test_smart_dry_shown_as_dry(self):
        ac = AC(ip="1.2.3.4", port=6444, device_id=1)
        ac._operational_mode = AC.OperationalMode.SMART_DRY
        self.assertEqual(mideaac.device_values(ac, False)[mideaac.UNIT_MODE], (1, "30"))

    def test_log_handler_hides_local_key(self):
        logged = []
        handler = mideaac.LogHandler(lambda t: logged.append(("debug", t)), lambda t: logged.append(("log", t)))
        logger = logging.getLogger("msmart.test")
        logger.addHandler(handler)
        logger.setLevel(logging.DEBUG)
        logger.propagate = False
        logger.info("Authentication with %s successful. Expiration: %s, Local key: %s",
                    "192.168.1.50:6444", "2026-10-03T21:20:45+00:00", "0123abcd" * 8)
        logger.error("Network error")
        self.assertEqual(logged, [("debug", "msmart: Authentication with 192.168.1.50:6444 successful. "
                                            "Expiration: 2026-10-03T21:20:45+00:00, Local key: ***"),
                                  ("log", "msmart: Network error")])


if __name__ == "__main__":
    unittest.main()
