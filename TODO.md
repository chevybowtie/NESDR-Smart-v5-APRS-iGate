Features:
* explore reverse beacon network (https://reversebeacon.net/)
* POCSAG pager decoding - using multimon-ng
* ACARS aircraft messaging - using rtl_acars_ng or acarsdec
* HD Radio NRSC-5 time - using nrsc5
* Radiosonde Tracking (Weather Balloons) - using radiosonde_auto_rx
* FT8 (HF Digital Mode) - wsjt-x (headless) or ft8d
* AIS (Automatic Identification System) - "ADS-B for ships" using rtl_ais
* APRS report to quantify how useful the fill-iGate is (filter on packets only handled by me)

Maintenance:
* turn on more ruff rules, starting with `B` (flake8-bugbear, common bug patterns; 7 findings on 2026-12-02). Later candidates: `I` (import sorting) and `UP` (newer Python syntax), about 200 findings together, mostly auto-fixable. Add them to `select` under `[tool.ruff.lint]` in all six `pyproject.toml` files
