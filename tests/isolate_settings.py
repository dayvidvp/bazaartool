"""Isoleert de tests van de echte data/settings.json (taal, overlay-geometrie).

Importeer deze module bovenaan een testbestand dat AppContext gebruikt. Zonder
dit lezen tests de instellingen van de gebruiker (bv. taal "en") en falen
Nederlandstalige asserts.
"""

from __future__ import annotations

try:  # moet vóór de TemporaryDirectory hieronder
    import _tmpdir  # noqa: F401
except ModuleNotFoundError:
    from tests import _tmpdir  # noqa: F401

import tempfile
from pathlib import Path

from backend import config

_TMP = tempfile.TemporaryDirectory(prefix="bazaar-test-settings-")
config.SETTINGS_FILE = Path(_TMP.name) / "settings.json"
