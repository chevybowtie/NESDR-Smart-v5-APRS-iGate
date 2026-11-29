# Radio Layer

How each mode gets data from the SDR.

| Mode | Source | Code |
|------|--------|------|
| APRS | `rtl_fm` subprocess producing demodulated audio, piped to Direwolf | `neo_core.radio.capture` (`RtlFmAudioCapture`) |
| WSPR (experimental) | IQ samples read directly with `pyrtlsdr` | `neo_wspr.wspr.capture` |
| ADS-B | `aircraft.json` written by `readsb` or `dump1090`; neo-rx does not control the SDR | `neo_adsb.adsb.capture` |

There is no shared SDR backend abstraction.

`--device-id` names an RTL-SDR by serial number or index; without it, APRS and
WSPR use the first device. APRS passes the value to `rtl_fm -d`, and WSPR
matches it the same way (`neo_core.radio.device`): a number below the device
count is an index, otherwise an exact serial, a serial prefix, or a serial
suffix. `aprs setup`, `aprs diagnostics`, and `adsb diagnostics` accept it for
their hardware checks. The ADS-B decoder selects its SDR in its own
configuration.
