"""Derive variants of the user's Direwolf configuration."""

from __future__ import annotations

from pathlib import Path


def disable_igate(config_text: str) -> str:
    """Return ``config_text`` with Direwolf's own APRS-IS features removed.

    Drops every ``IG*`` directive (server, login, filters, transmit options),
    ``IBEACON``, and any beacon addressed to ``sendto=IG``, together with
    their backslash continuation lines. Everything else is left untouched.
    Dropped lines are not kept as comments, so the passcode is not copied.
    """
    kept: list[str] = []
    entry: list[str] = []
    for line in config_text.splitlines(keepends=True):
        entry.append(line)
        if line.rstrip().endswith("\\"):
            continue
        if not _uses_aprs_is(entry):
            kept.extend(entry)
        entry = []
    if entry and not _uses_aprs_is(entry):
        kept.extend(entry)
    return "".join(kept)


def write_modem_only_config(source: Path, target_dir: Path) -> Path:
    """Write a copy of ``source`` with APRS-IS disabled and return its path.

    neo-rx is the only APRS-IS client, so Direwolf must act purely as a modem.
    ``target_dir`` is created if necessary. Raises ``OSError`` if the source
    cannot be read or the copy written.
    """
    text = source.read_text(encoding="utf-8", errors="surrogateescape")
    target_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
    target = target_dir / "direwolf.conf"
    target.write_text(disable_igate(text), encoding="utf-8", errors="surrogateescape")
    return target


def _uses_aprs_is(entry: list[str]) -> bool:
    """True if one logical configuration entry talks to APRS-IS."""
    words = " ".join(line.rstrip().rstrip("\\") for line in entry).upper().split()
    if not words:
        return False
    keyword = words[0]
    if keyword.startswith("IG") or keyword == "IBEACON":
        return True
    return keyword.endswith("BEACON") and "SENDTO=IG" in words[1:]
