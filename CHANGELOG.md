# Changelog

## 1.3.2-beta.1

This is a test version. Install it only if your lights lose the Bluetooth connection every 100 seconds or so.

### Bluetooth connection

- **The integration now asks for the connection timing that a phone uses.** One second after connecting, it asks Home Assistant for a 30–50 ms connection interval. Before, the connection kept Home Assistant's own faster timing, and MIST O+ YW lights on a Raspberry Pi ended the connection 95 seconds after every connect. Whether this stops the disconnects is what this version is meant to find out.
- **How to check.** Enable debug logging for ONF Light for 5 minutes. The line `Asked for a 30-50 ms connection interval` should follow each connect, and `dropped the connection after 95 s` should no longer appear.
- **Nothing changes where Home Assistant cannot set the timing.** That is the case on older Home Assistant versions.

## 1.3.1

### Device configuration

- **The Device Configuration dialog now opens with a short menu.** Choose **Timer Schedules** or **Connection Settings**. Before, both were on one page with up to 29 fields.
- **Each timer has its own section on the Timer Schedules page.** The sections of enabled timers are open and the others are closed. Open a section to turn that timer on or to change it.
- **Saving connection settings no longer sends the timer schedule to the light.** Before, changing any setting sent the schedule again, and if no timers were enabled in Home Assistant, that cleared timers you had set in the ONF Link app. To send the schedule again, for example after manual control switched it off, save the Timer Schedules page.

## 1.3.0

### Bluetooth connection fixes

- **Lights reconnect by themselves after a lost connection.** Home Assistant now tries again every 30 seconds, and you can change this with the new **Reconnect Interval** setting in the device configuration. Before, the wait was up to six times the poll interval. With polling disabled it never tried again by itself, and kept showing the last state you asked for.
- **A stuck Bluetooth call no longer blocks the light forever.** Every Bluetooth operation now has a time limit. Before, one call that never finished blocked all later commands, and reloading the integration did not help.
- **One missed reply to a state read no longer drops the connection.** The read is first sent again over the same connection.
- **Connections are no longer left open by accident.** Moving a slider while the light was connecting or disconnecting could leave a connection open that nothing used, which can keep the light from being found again. Leftover connections, also from before a restart, are now closed before connecting.
- **Repeated disconnects no longer use up system resources.** Each unexpected disconnect left a system connection open on recent Home Assistant versions.
- **Fewer log messages.** A light that can't be reached is logged as a warning once, and again when it is back.

## 1.2.1

### Fixes

- **Saving the Device Configuration dialog works again.** In 1.2.0, pressing Submit always showed "Unknown error occurred" and nothing was saved. This affected the poll interval, idle disconnect and clock sync settings, as well as the timer slots. Settings you saved before 1.2.0 were not changed.

## 1.2.0

This release compares the integration with the official ONF Link app (version 2.5.1) and makes it behave the same way. It also fixes several Bluetooth connection problems.

### ⚠️ Please read before updating

**Blue-white models now use the app's colour temperature scale.** This affects ONF-1S, ONF-1P, ONF-1S+, ONF-1P+, ONF-3S+, ONF-3P+, FLAT NANO+ BW and MIST O+ BW.

- Before this release, these lights showed 3000–6500 K in Home Assistant, and the scale ran the wrong way. Choosing a warm colour actually made the light fully blue.
- The range now matches the ONF Link app: 6500 K (white) to 20500 K (blue). On the MIST O+ BW it is 7000 K to 21000 K.
- **If you have automations or scenes that set a colour temperature on one of these lights, check them and pick new values.** The old numbers will now give a different colour.
- Saved timer schedules are not affected. The light keeps doing exactly what it did before, and only the Kelvin number shown in Home Assistant changes.

Other tunable-white models and brightness-only models are unchanged.

### Timer schedules

- **Schedules now show up in the ONF Link app.** Enabled slots are written to the light in order with no gaps, the same way the app does it. For example, if you only enable slots 2 and 4, the light stores them as its first and second timers.
- **Brightness-only models use the app's current timer commands.** This covers FLAT NANO+, FLAT NANO++, FLAT NANO+ S, MIST O+ W and MIST O+ S. Each slot's start time is now used as you set it.
- **Schedules saved while the light is out of range are no longer lost.** The schedule is kept and sent automatically the next time Home Assistant reaches the light. This also applies when you clear timers while the light is offline.
- **The Set Timer and Clear Timer actions report an error** when the light can't be reached, instead of appearing to succeed.
- **The Set Timer action rejects invalid times** such as 25:00. When you leave out the colour temperature, it now uses the middle of the light's range, like the settings dialog.
- **The settings dialog closes right away** when you save. The schedule is sent in the background.

### Bluetooth connection fixes

- **The idle disconnect now really disconnects.** Previously the connection stayed open after the idle timeout, which could stop the ONF Link app from connecting and could use up a Bluetooth proxy slot.
- **Connections are more reliable, especially through ESPHome Bluetooth proxies.** The integration now connects the way Home Assistant recommends, with automatic retries.
- **The Bluetooth Connection sensor updates immediately** when the light goes out of range.
- **Turning a light off no longer hangs** when the light is unreachable. The action returns right away, just like turning on.
- **Dragging a brightness or colour slider quickly** now always ends on the last value you chose.
- **Less Bluetooth traffic.** The light was being polled twice, once by the integration and once by Home Assistant. It is now polled only on the interval you set in the options.
- **An idle disconnect of 0 seconds** now disconnects right after each command, as the setting describes. Before, it waited about 5 seconds.

### Other fixes

- **Device clock sync now uses Home Assistant's time zone.** Docker installs often run in UTC, which could make on-device schedules fire hours early or late.
- **Timer and clock commands now wait for the light to confirm them**, as the app does. This prevents occasional false "unavailable" states and log warnings right after saving a schedule.
- **The Sync Device Clock button shows an error** when the light can't be reached.
- **The firmware version and clock sync are retried automatically** if they fail on the first connection.
- **The light's state is read as soon as Home Assistant starts**, instead of after the first poll interval.
- **Diagnostic sensors show values immediately at startup**, instead of being empty for the first 30 seconds.
- **The high-resolution integration icon now displays correctly.**

### Requirements

The minimum Home Assistant version is still 2024.12.0. No configuration changes are needed.

## 1.1.0

Earlier release. See the [commit history](https://github.com/EnderDragonEP/ONF-Light_HACS/commits/main) for details.
