## RTL-SDR Thermal Issues

**Symptoms**: RTL-SDR device disappears after sustained operation, runs hot, or causes readsb/decoder to crash.

**Root Cause**: Auto-gain setting (`--gain auto`) causes RTL-SDR RF amplifier to operate at maximum power, generating excessive heat that can trigger thermal shutdown.

**Solution**:
1. Use fixed gain instead of auto-gain (e.g., `--gain 35` instead of `--gain auto`)
   - This reduces RF amplifier power by ~50-60%
   - Typical stable gains range from 20-48 dB depending on your location
2. Use serial number device addressing instead of USB index
   - ❌ Fragile: `--device 0` (breaks after USB re-enumeration)
   - ✅ Robust: `--device=67411606` (based on physical hardware ID)
3. Discover your device's serial: `neo-rx adsb find-devices`

**Configuration Update Example** (for readsb in `/etc/default/readsb`):
```bash
# Before (thermal issues)
RECEIVER_OPTIONS="--device 0 --device-type rtlsdr --gain auto --ppm 0"

# After (stable)
RECEIVER_OPTIONS="--device=67411606 --device-type rtlsdr --gain 35 --ppm 0"
```

**Verification**:
- Run `neo-rx adsb diagnostics --verbose` to confirm config validation passes
- Watch for: `device_addressing: serial_number (robust)` and `gain_setting: 35`

---

## iGate beacons but hears nothing

**Symptoms**: `neo-rx aprs listen` keeps sending its position beacon, but the log shows no new frames for hours. `neo-rx aprs summary` shows stations last heard long ago, and `journalctl --user -u neo-rx-aprs` shows no errors.

**Root cause**: the SDR dropped off the USB bus and came back, for example when the cable or dongle was knocked. It then has a new USB device number, but `rtl_fm` stays attached to the old one: it keeps running and receives nothing. To confirm, look for a line like `usb 1-4: new high-speed USB device number 20` in `journalctl -k`, with the time of your last frame just before it.

**Solution**:
1. Restart the listener: `systemctl --user restart neo-rx-aprs`.
2. Use a serial number for the APRS device (`neo-rx aprs setup --device-id <serial>`). With a serial number, current versions notice the drop and restart `rtl_fm` and Direwolf by themselves, logging `The SDR came back on the USB bus; restarting rtl_fm/Direwolf`. With a device index, or when several dongles share one serial number, the log says `Not watching the SDR's USB connection` and you must restart it yourself. This check works on Linux only.
3. Find out why it dropped. Secure the dongle and its cable, and avoid pulling on the antenna cable. A short cable, a different port, or a powered hub can help.

---

## General Troubleshooting Tips
- Verify the dongle is hearing RF by piping audio to PulseAudio speakers:
	`rtl_fm -f 146520000 -M fm -s 22050 -g 35 | paplay --raw --rate=22050 --channels=1 --format=s16le --`
	Replace `146520000` with the frequency carrying the APRS audio, and adjust
	gain (`-g`) or center frequency slightly if the tones sound weak.
- Start with the default `rtl_fm` demodulation options when testing a new RTL-SDR.
  If live APRS decoding fails but the signal is present, compare one processing
  option at a time, then record confirmed results with the dongle model, tuner,
  and `rtl-sdr` version:
  - `-E deemp` enables FM de-emphasis, which changes the demodulated audio response.
  - `-A fast` selects a faster approximate FM demodulation math method.
  - `-F 9` enables the low-leakage FIR filter when downsampling.
  Do not assume an option improves compatibility; retain it only when it
  produces repeatable decodes on that receiver.
- Use `neo-rx aprs setup` (it offers to measure) or `rtl_test -p`, which runs until you press Ctrl-C and prints its readings as it goes, to measure your dongle's PPM error, and update the config (`ppm_correction`) so rtl_fm and the CLI stay on frequency.
- If the CLI isn't decoding your handheld, double-check that the handheld is
  transmitting on the frequency being monitored; small offsets are enough to
  confuse Direwolf.
- Use `neo-rx {mode} find-devices` to discover RTL-SDR serial numbers before configuration, ensuring robust device addressing.
