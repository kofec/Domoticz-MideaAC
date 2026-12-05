# A Python plugin for Domoticz to control Midea air conditioners over the local network.
# The same Wi-Fi module is used by Sinclair, Comfee, Electrolux, Inventor, Pioneer, Qlima and
# other brands - every unit that works with the NetHome Plus, Midea Air or MSmartHome app.
#
# Author: kofec
#
# Based on msmart-ng: https://github.com/mill1000/midea-msmart
#
# v0.1.0 - initial version: power, mode, setpoint, fan, swing, eco, turbo, display,
#          indoor/outdoor temperature and filter reminder; V3 devices with token and key
# v0.2.0 - optional extra data: indoor fan speed, compressor frequency, indoor coil temperature,
#          power and energy (parameter "Extra data", off by default)
# v0.2.1 - energy format binary with the counter in 0.01 kWh (Sinclair: 10 Wh per step)
# v0.2.2 - connection closed after every request: the unit closes idle connections, every
#          second poll was lost on the dead one and sockets stayed in CLOSE_WAIT
"""
<plugin key="MideaAC" name="Midea air conditioner (LAN)" author="kofec" version="0.2.2" wikilink="https://github.com/mill1000/midea-msmart" externallink="https://github.com/kofec/Domoticz-MideaAC">
    <description>
        <h2>Midea air conditioner (LAN)</h2>
        Local control of Midea air conditioners and their rebrands (Sinclair, Comfee, ...) with msmart-ng.<br/>
        Device ID, token and key: <tt>msmart-ng discover IP_ADDRESS</tt>.
        Token and key are needed only for V3 devices.
    </description>
    <params>
        <param field="Address" label="IP Address" width="200px" required="true" default=""/>
        <param field="Port" label="Port" width="60px" required="true" default="6444"/>
        <param field="Mode1" label="Device ID" width="200px" required="true" default=""/>
        <param field="Mode2" label="Token (V3)" width="400px" default="" password="true"/>
        <param field="Mode3" label="Key (V3)" width="400px" default="" password="true"/>
        <param field="Mode4" label="Check every x seconds" width="40px" required="true" default="30"/>
        <param field="Mode5" label="Extra data" width="250px">
            <options>
                <option label="Off" value="Off" default="true"/>
                <option label="Fan speed, compressor, coil" value="Running"/>
                <option label="... and energy (BCD)" value="EnergyBCD"/>
                <option label="... and energy (binary, 0.1 kWh)" value="EnergyBinary"/>
                <option label="... and energy (binary, 0.01 kWh)" value="EnergyBinary001"/>
            </options>
        </param>
        <param field="Mode6" label="Debug" width="75px">
            <options>
                <option label="True" value="Debug"/>
                <option label="False" value="Normal" default="true"/>
            </options>
        </param>
    </params>
</plugin>
"""
import Domoticz
import datetime
import logging

import mideaac

SECRET_PARAMETERS = ("Mode2", "Mode3")  # token and key


class BasePlugin:

    def __init__(self):
        self.worker = None
        self.pollInterval = datetime.timedelta(seconds=30)
        self.nextPoll = datetime.datetime.now()
        self.failed = False
        self.errorCode = 0
        self.logHandler = None

    def onStart(self):
        if Parameters["Mode6"] == "Debug":
            Domoticz.Debugging(1)
            DumpConfigToLog()
        else:
            Domoticz.Debugging(0)

        self.logHandler = mideaac.LogHandler(Domoticz.Debug, Domoticz.Log)
        msmartLogger = logging.getLogger("msmart")
        msmartLogger.addHandler(self.logHandler)
        msmartLogger.setLevel(logging.DEBUG if Parameters["Mode6"] == "Debug" else logging.WARNING)
        msmartLogger.propagate = False

        try:
            deviceId = int(Parameters["Mode1"])
            port = int(Parameters["Port"] or 6444)
        except ValueError:
            Domoticz.Error("Device ID and port must be numbers - see msmart-ng discover")
            return

        self.pollInterval = datetime.timedelta(seconds=max(10, int(Parameters["Mode4"] or 30)))
        # onStart does not talk to the device, so an unreachable unit does not stop the plugin;
        # devices are created on the first successful status
        connection = mideaac.Connection(Parameters["Address"], port, deviceId,
                                        Parameters["Mode2"].strip(), Parameters["Mode3"].strip(),
                                        Parameters.get("Mode5") or mideaac.EXTRA_OFF)
        self.worker = mideaac.Worker(connection, self.updateDevices, self.requestFailed)
        self.worker.start()

        Domoticz.Heartbeat(10)
        self.onHeartbeat()

    def onStop(self):
        if self.worker is not None:
            self.worker.stop()
        if self.logHandler is not None:
            logging.getLogger("msmart").removeHandler(self.logHandler)
        Domoticz.Debugging(0)

    def onHeartbeat(self):
        now = datetime.datetime.now()
        # A unit that does not answer must not pile up polls behind the running one
        if self.worker is not None and now >= self.nextPoll and not self.worker.pending():
            self.nextPoll = now + self.pollInterval
            self.worker.poll()

    def onCommand(self, Unit, Command, Level, Hue):
        Domoticz.Debug("onCommand called for Unit %d: Parameter '%s', Level: %s" % (Unit, Command, Level))
        if self.worker is None:
            Domoticz.Error("Plugin is not configured - command ignored")
            return
        self.worker.command(Unit, Command, Level)
        # The command returns the new state, the next poll may wait a full interval
        self.nextPoll = datetime.datetime.now() + self.pollInterval

    def requestFailed(self, request, error):
        # An unplugged air conditioner should not flood the log on every poll
        if request != "status" or not self.failed:
            Domoticz.Error("Request %s failed: %s" % (request, error))
        else:
            Domoticz.Debug("Status request failed: %s" % error)
        if request == "status":
            self.failed = True

    def updateDevices(self, values):
        if self.failed:
            Domoticz.Log("Air conditioner responds again")
        self.failed = False
        Domoticz.Debug("Status: " + str(values))

        errorCode = self.worker.connection.ac.error_code or 0
        if errorCode != self.errorCode:
            if errorCode:
                Domoticz.Error("Air conditioner reports error code %d" % errorCode)
            else:
                Domoticz.Log("Air conditioner error code cleared")
            self.errorCode = errorCode

        for unit, (nValue, sValue) in values.items():
            UpdateDevice(unit, nValue, sValue, AlwaysUpdate=unit in mideaac.SENSOR_UNITS)


global _plugin
_plugin = BasePlugin()


def onStart():
    global _plugin
    _plugin.onStart()


def onStop():
    global _plugin
    _plugin.onStop()


def onCommand(Unit, Command, Level, Hue):
    global _plugin
    _plugin.onCommand(Unit, Command, Level, Hue)


def onHeartbeat():
    global _plugin
    _plugin.onHeartbeat()


# Generic helper functions
def DumpConfigToLog():
    for x in Parameters:
        if Parameters[x] != "" and x not in SECRET_PARAMETERS:
            Domoticz.Debug("'" + x + "':'" + str(Parameters[x]) + "'")
    Domoticz.Debug("Device count: " + str(len(Devices)))
    for x in Devices:
        Domoticz.Debug("Device:           " + str(x) + " - " + str(Devices[x]))
        Domoticz.Debug("Device ID:       '" + str(Devices[x].ID) + "'")
        Domoticz.Debug("Device Name:     '" + Devices[x].Name + "'")
        Domoticz.Debug("Device nValue:    " + str(Devices[x].nValue))
        Domoticz.Debug("Device sValue:   '" + Devices[x].sValue + "'")
        Domoticz.Debug("Device LastLevel: " + str(Devices[x].LastLevel))


def UpdateDevice(Unit, nValue, sValue, AlwaysUpdate=False):
    # Create the device on first use (also after the user deleted it)
    if Unit not in Devices:
        options = dict(mideaac.DEVICES[Unit])
        Domoticz.Log("Creating device Unit=%d; Name='%s'" % (Unit, options["Name"]))
        Domoticz.Device(Unit=Unit, **options).Create()
        if Unit not in Devices:
            return
    if AlwaysUpdate or Devices[Unit].nValue != nValue or Devices[Unit].sValue != sValue:
        Devices[Unit].Update(nValue=nValue, sValue=sValue)
        Domoticz.Debug("Update %d:'%s' (%s)" % (nValue, sValue, Devices[Unit].Name))
