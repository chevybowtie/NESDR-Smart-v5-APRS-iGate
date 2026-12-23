# Radio Layer

How each mode gets data from the SDR.

| Mode | Source | Code |
|------|--------|------|
| APRS | `rtl_fm` subprocess producing demodulated audio, piped to Direwolf | `neo_core.radio.capture` (`RtlFmAudioCapture`) |
| WSPR (experimental) | IQ samples read directly with `pyrtlsdr` | `neo_wspr.wspr.capture` |
| ADS-B | `aircraft.json` written by `readsb` or `dump1090`; neo-rx does not control the SDR | `neo_adsb.adsb.capture` |

There is no shared SDR backend abstraction.

## Choosing the SDR

Each mode can have its own device saved in `config.toml`:

```toml
[devices]
aprs = "11111111"
wspr = "22222222"
adsb = "33333333"
```

`neo_core.radio.device.choose_device` picks `--device-id` if given, otherwise
the saved device, otherwise the first one. `setup --device-id` saves the choice.
The table is read separately from the station settings, so a file may hold only
devices.

A value is a serial number or index. APRS passes it to `rtl_fm -d`, and WSPR
matches it the same way: a number below the device count is an index, otherwise
an exact serial, a serial prefix, or a serial suffix.

The ADS-B decoder opens its SDR according to its own configuration. `adsb setup`
and `adsb diagnostics` only compare the saved value with `/etc/default/readsb`.
