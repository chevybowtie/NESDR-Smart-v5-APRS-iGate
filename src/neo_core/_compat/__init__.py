"""Compatibility shims for third-party dependencies."""

from __future__ import annotations

import importlib
import warnings

# Suppress pkg_resources deprecation warning globally for this package
warnings.filterwarnings(
    "ignore", message="pkg_resources is deprecated", category=UserWarning
)


def prepare_rtlsdr() -> None:
    """Ensure the ``rtlsdr`` module loads without deprecated APIs."""

    try:
        compat_module = importlib.import_module("neo_core._compat.rtlsdr")
    except ModuleNotFoundError:  # pragma: no cover - shim missing only in broken envs
        return

    # Suppress pkg_resources deprecation warning
    import warnings

    warnings.filterwarnings(
        "ignore", message="pkg_resources is deprecated", category=UserWarning
    )

    patch_func = getattr(compat_module, "ensure_patched_rtlsdr", None)
    if callable(patch_func):
        patch_func()
