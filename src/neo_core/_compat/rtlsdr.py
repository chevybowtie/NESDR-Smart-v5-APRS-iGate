"""Compatibility shims for pyrtlsdr and related SDR libs.

Provides a best-effort `prepare_rtlsdr` that avoids importing heavy
dependencies during tests by injecting a lightweight stub module if
`rtlsdr` is unavailable, and `ensure_patched_rtlsdr`, which patches the
real `pyrtlsdr` source (when it is installed) to drop its deprecated
`pkg_resources` import.
"""

from __future__ import annotations

import importlib.util
import types
import sys
from typing import Callable


def prepare_rtlsdr() -> None:
    """Install a minimal stub for `rtlsdr` if import would fail.

    The stub exposes `RtlSdr.get_device_count()` and instance methods
    `set_ppm_offset()` and `close()` sufficient for calibration/tests.
    """
    # If rtlsdr already importable, do nothing
    try:
        __import__("rtlsdr")
        return
    except Exception:
        pass

    # Provide a minimal stub to satisfy code paths in tests
    mod = types.ModuleType("rtlsdr")

    class _RtlSdr:
        @staticmethod
        def get_device_count() -> int:
            # Default to one device present for positive-path tests; tests
            # can override by monkeypatching if needed
            return 1

        def set_ppm_offset(self, _ppm: int) -> None:  # noqa: D401
            return None

        def close(self) -> None:
            return None

    setattr(mod, "RtlSdr", _RtlSdr)
    sys.modules["rtlsdr"] = mod


def _patch_source(source: str) -> str:
    """Drop the ``pkg_resources`` import and use importlib.metadata instead."""
    if "pkg_resources" not in source:
        return source

    updated = source.replace("import pkg_resources\n", "")

    sentinel = (
        "try:\n"
        "    __version__ = pkg_resources.require('pyrtlsdr')[0].version\n"
        "except: # pragma: no cover\n"
        "    __version__ = 'unknown'\n"
    )

    replacement = (
        "try:\n"
        "    from importlib import metadata as _importlib_metadata\n"
        "except ImportError:  # pragma: no cover\n"
        "    import importlib_metadata as _importlib_metadata\n\n"
        "try:\n"
        "    __version__ = _importlib_metadata.version('pyrtlsdr')\n"
        "except _importlib_metadata.PackageNotFoundError:  # pragma: no cover\n"
        "    __version__ = 'unknown'\n"
    )

    if sentinel in updated:
        return updated.replace(sentinel, replacement)

    # Fall back to appending replacement logic for future source variants.
    return updated + "\n" + replacement


def ensure_patched_rtlsdr() -> None:
    """Load ``rtlsdr`` with a patched version block if possible."""
    if "rtlsdr" in sys.modules:
        return

    spec = importlib.util.find_spec("rtlsdr")
    if spec is None or spec.loader is None or spec.origin is None:
        return

    get_source: Callable[[str], str | None] | None = getattr(
        spec.loader, "get_source", None
    )
    if get_source is None:
        return

    source = get_source("rtlsdr")
    if source is None:
        return

    patched_source = _patch_source(source)

    module = importlib.util.module_from_spec(spec)
    module_dict = module.__dict__
    module_dict.setdefault("__file__", spec.origin)
    module_dict.setdefault("__loader__", spec.loader)
    module_dict.setdefault("__package__", spec.name)
    module_dict.setdefault("__spec__", spec)
    if spec.submodule_search_locations is not None:
        module_dict.setdefault("__path__", list(spec.submodule_search_locations))

    sys.modules[spec.name] = module
    try:
        # Import numpy first to prevent reload warning
        import numpy  # noqa: F401

        exec(compile(patched_source, spec.origin, "exec"), module_dict)
    except Exception:
        sys.modules.pop(spec.name, None)
        raise
