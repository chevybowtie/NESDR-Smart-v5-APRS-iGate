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


def set_kiss_port(config_text: str, port: int) -> str:
    """Return ``config_text`` with ``port`` as its only KISS TCP port."""
    kept = [
        line
        for line in config_text.splitlines(keepends=True)
        if line.split()[:1] == [] or line.split()[0].upper() != "KISSPORT"
    ]
    if kept and not kept[-1].endswith("\n"):
        kept[-1] += "\n"
    # "KISSPORT 0" also closes Direwolf's default port, 8001, which another
    # listener may be using.
    return "".join(kept) + f"KISSPORT 0\nKISSPORT {port}\n"


def write_modem_only_config(
    source: Path, target_dir: Path, *, kiss_port: int | None = None
) -> Path:
    """Write a copy of ``source`` with APRS-IS disabled and return its path.

    neo-rx is the only APRS-IS client, so Direwolf must act purely as a modem.
    ``kiss_port``, if given, replaces the configured KISS port.
    ``target_dir`` is created if necessary. Raises ``OSError`` if the source
    cannot be read or the copy written.
    """
    text = disable_igate(source.read_text(encoding="utf-8", errors="surrogateescape"))
    if kiss_port is not None:
        text = set_kiss_port(text, kiss_port)
    target_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
    target = target_dir / "direwolf.conf"
    target.write_text(text, encoding="utf-8", errors="surrogateescape")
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
