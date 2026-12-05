# Domoticz-MideaAC
Domoticz plugin for Midea air conditioners and their rebrands - local control over the LAN,
no cloud needed after setup.

The Midea Wi-Fi module (SSID `net_ac_XXXX` during pairing) is used by Sinclair, Comfee,
Electrolux, Inventor, Pioneer, Qlima, Toshiba and other brands: if the unit works with the
**NetHome Plus**, **Midea Air** or **MSmartHome** app, it most likely works with this plugin.

* Based on [msmart-ng](https://github.com/mill1000/midea-msmart) by mill1000
* Tested with a Sinclair split unit (protocol V3), msmart-ng 2026.9.0, Domoticz 2026.3, Python 3.11

## Devices

Devices are created when the air conditioner reports the first value for them. Eco, Turbo,
Display, Swing and Filter only if the unit reports the capability.

| Unit | Device | Values |
|---|---|---|
| 1 | Power | On / Off |
| 2 | Mode | selector: 10 Auto, 20 Cool, 30 Dry, 40 Heat, 50 Fan |
| 3 | Setpoint | 16-30 °C (clamped to the range of the unit), step 0.5 |
| 4 | Fan | selector: 10 Auto, 20 Silent, 30 Low, 40 Medium, 50 High, 60 Max |
| 5 | Swing | selector: 10 Off, 20 Vertical, 30 Horizontal, 40 Both |
| 6 | Indoor temperature | sensor of the indoor unit |
| 7 | Outdoor temperature | created when the outdoor unit runs - it reports nothing while the unit is off |
| 8 | Eco | On / Off (turns Turbo off) |
| 9 | Turbo | On / Off (turns Eco off) |
| 10 | Display | On / Off |
| 11 | Filter | alert: OK / Clean filter |
| 12 | Fan speed | indoor fan, rpm - extra data |
| 13 | Compressor | compressor frequency, Hz (0 = compressor stopped) - extra data |
| 14 | Indoor coil temperature | heat exchanger of the indoor unit - extra data |
| 15 | Energy | power (W) and energy counter of the unit - extra data with energy |

### Extra data

Parameter **Extra data** asks the unit for more than its state on every poll (msmart-ng group
data). It is off by default: a unit that does not answer these requests would time out on every
poll.

* **Fan speed, compressor, coil** - units 12-14.
* **... and energy (BCD / binary 0.1 kWh / binary 0.01 kWh)** - also unit 15. Units encode the
  energy data in different formats and do not say which. Check with debug on:
  `Group 4 (energy data) response payload` in the log - bytes 4-7 are the energy counter,
  16-18 the power. A digit A-F in them (e.g. `00007b37`) means binary. Then run the unit for
  ten minutes with the compressor on and compare: the counter in Domoticz should grow as much
  as the power adds up to. If it grows 10x faster, the counter is in 0.01 kWh.
  The Sinclair unit counts in 0.01 kWh: 12 steps for 129 Wh in heating.
  Many units report energy without announcing it in their capabilities.

The power is what the unit reports, the counter is the unit's own total since installation;
Domoticz shows the daily use from its changes.

Mode, setpoint and fan can be set while the unit is off.
Error codes reported by the unit go to the Domoticz log.

Example: heat to 21.5 °C from a script, with `idx` of the devices above:
```
http://DOMOTICZ/json.htm?type=command&param=switchlight&idx=MODE_IDX&switchcmd=Set%20Level&level=40
http://DOMOTICZ/json.htm?type=command&param=setsetpoint&idx=SETPOINT_IDX&setpoint=21.5
http://DOMOTICZ/json.htm?type=command&param=switchlight&idx=POWER_IDX&switchcmd=On
```

## Installation

```
pip3 install msmart-ng
```
msmart-ng needs Python 3.10 or newer. It uses `pycryptodome` (not `cryptography`), so it runs
inside the Domoticz process next to plugins that use `cryptography` (e.g. TinyTUYA).

Find the device and - for V3 devices - get its token and key:
```
msmart-ng discover 192.168.1.50
```
`discover` asks the Midea cloud for the token and key once (built-in account; `--account` and
`--password` to use your NetHome Plus / MSmartHome login, `--region` if needed). After that the
plugin talks to the unit only over the LAN.

Check that the unit answers with these values:
```
msmart-ng query 192.168.1.50 --id DEVICE_ID --token TOKEN --key KEY --capabilities
```

Get the plugin into the Domoticz plugins directory:
```
cd YOUR_DOMOTICZ_PATH/plugins
git clone https://github.com/kofec/Domoticz-MideaAC
```

Restart Domoticz
* Go to Setup > Hardware and create new Hardware with type: Midea air conditioner (LAN)
* Enter IP address, port (6444), device ID, token and key (V3 only) and poll interval

The plugin does not talk to the unit in `onStart`, so an unreachable air conditioner does not
stop it - it retries on the next poll and reports the failure once, not on every poll.

## Update
```
cd YOUR_DOMOTICZ_PATH/plugins/Domoticz-MideaAC
git pull
pip3 install -U msmart-ng
```
* Restart Domoticz

## How it works
msmart-ng is asynchronous. The plugin runs it in its own thread with its own asyncio event
loop, so Domoticz callbacks never wait for the network. The connection to the unit stays open
between polls; msmart-ng re-authenticates V3 devices on its own every 12 hours.

Every command first reads the current state of the unit and then sends the whole state with the
one change - so changes made with the remote or the phone app since the last poll are kept.

## Tests
```
pip3 install msmart-ng
python3 -m unittest discover -s tests -v
```
The tests use a fake Domoticz module and msmart-ng's `AirConditioner` with the network replaced.

## Troubleshooting
* Set Debug to True in the hardware settings - msmart-ng messages appear in the Domoticz log
  prefixed with `msmart:`. The token and key are never logged.
* `no response` / `timeout` - check the IP address (give the unit a DHCP reservation) and that
  port 6444 is reachable from Domoticz.
* `Authentication failed` - token and key do not belong to this device ID; run `msmart-ng discover` again.
* Swing, Eco, Turbo, Display and Filter appear only after the unit answered the capabilities
  request; until then the plugin retries it on every poll.
