# Radios known to work

`neo-rx` is built for RTL-SDR dongles (RTL2832U-based USB receivers) driven by the `rtl-sdr` tools. Other kinds of SDR are untested.

This list records what has been run for real, not what should work in theory. A dongle that is not listed may well work. If you try one, add it (see the end of this page).

## Tested

| Radio | USB ID | Tuner | Modes tested | Notes |
|---|---|---|---|---|
| Nooelec NESDR Smart v5 | not recorded | R820T2 (maker's specification) | ADS-B (`readsb` and `tar1090`) | The dongle the project's documentation is written around. |
| Generic RTL2832U dongle | `0bda:2832` | FC0013 | APRS iGate, several days | Heard the same nearby station reliably, like the dongle below. Needed about -18 ppm. |
| Generic RTL2838UHIDIR dongle (Realtek, no brand) | `0bda:2838` | FC0013 | APRS iGate, about a week | About the same reception as the dongle above. Needed about -3 ppm. |

"Tested" means it ran under `neo-rx` for the stated mode on real signals. WSPR has not been run on any hardware, because WSPR mode does not work end to end yet (see [WSPR known problems](wspr.md#known-problems)).

The two generic dongles above were compared on the same antenna, one after the other, on 144.390 MHz. Their results were close, so an inexpensive FC0013 dongle is a reasonable APRS receiver.

## Things to know about specific radios

### FC0013 tuners

- The gain steps are few and the maximum is 19.7 dB. A `gain` setting above that is not useful. `rtl_test -t` lists the steps.
- `rtl_test -t` reports "No E4000 tuner found, aborting" after it has identified the FC0013. That message is harmless: the test is for another tuner family.
- Cheap dongles are often off frequency by tens of ppm, and each unit differs, even two of the same model. Measure each dongle and set `ppm_correction` (see below). `neo-rx` keeps one correction for all modes, so change it when you change dongle.

### Dongles that share a serial number

Many unbranded dongles carry the factory serial `00000001`. If you plug in two with the same serial:

- they cannot be told apart by serial number, only by index, and the index can change when a dongle re-enumerates, which is what [`docs/diagnostics.md`](diagnostics.md) warns against;
- the USB drop-out check (see [troubleshooting](troubleshooting.md#igate-beacons-but-hears-nothing)) switches itself off and logs why.

Give each dongle its own serial with `rtl_eeprom -d <index> -s <new serial>` and replug it, or keep only one of them plugged in.

## Measuring a dongle's frequency error

`neo-rx aprs setup` can measure the error for you. It runs `rtl_test -p` for about three minutes and offers the result as the `ppm_correction`. That estimate starts out noisy and settles slowly (in one test it read -16 after a minute, against about -3 measured on the air), so treat it as a rough starting point. For a more exact value, measure against a known signal as described here.

You need a strong signal on a known frequency. In the United States, a NOAA weather radio station (162.400 to 162.550 MHz) is steady and strong. Tune to it with `rtl_fm`, measure how far the carrier is from where it should be, and divide by the frequency to get ppm. `rtl_test -p` also reports a running estimate. Put the result in `ppm_correction` under `[radio]` in `config.toml`.

Check it afterwards: a correct setting leaves the carrier within a few hundred hertz of the right frequency, which is well within what APRS decoding tolerates.

## Practical advice

- Fix the dongle and its cable in place. A dongle that is knocked can drop off the USB bus and come back with a new device number. Current versions notice and restart the receiver (see [troubleshooting](troubleshooting.md#igate-beacons-but-hears-nothing)), but a steady connection is better.
- Use one dongle for each mode that runs at the same time. ADS-B and APRS need separate dongles, and so do APRS and WSPR.
- Choose the dongle by serial number, not by index (`neo-rx aprs find-devices` lists them).

## Adding a radio to this list

If you run `neo-rx` on a dongle that is not listed, please add a row to the table. Include:

1. The brand and model as sold, and the USB ID from `lsusb`.
2. The tuner, from `rtl_test -t`.
3. Which modes you ran and for how long.
4. The `ppm_correction` you needed, and anything that went wrong.

Leave out serial numbers, station callsigns and your location.
