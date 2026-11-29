# Radio Layer

How each mode gets data from the SDR.

| Mode | Source | Code |
|------|--------|------|
| APRS | `rtl_fm` subprocess producing demodulated audio, piped to Direwolf | `neo_core.radio.capture` (`RtlFmAudioCapture`) |
| WSPR (experimental) | IQ samples read directly with `pyrtlsdr` | `neo_wspr.wspr.capture` |
| ADS-B | `aircraft.json` written by `readsb` or `dump1090`; neo-rx does not control the SDR | `neo_adsb.adsb.capture` |

There is no shared SDR backend abstraction.

Device selection is not implemented: `--device-id` is accepted but ignored, APRS
uses device index 0, and WSPR opens the first device. To run several modes at
once, assign devices in the ADS-B decoder's own configuration and check which
dongle each mode opens.
