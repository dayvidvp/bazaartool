"""Plaatst tijdelijke bestanden in <repo>/.tmp in plaats van de systeem-TEMP.

Sandbox-agents mogen alleen binnen hun taakmap schrijven; de systeem-TEMP ligt
daarbuiten. Importeer deze module als eerste import in elk testbestand dat
tempfile gebruikt (of indirect via ``isolate_settings``). Idempotent.
"""

from __future__ import annotations

import os
import tempfile
import threading
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
TMP_DIR = REPO_ROOT / ".tmp"


def _allow_inherited_acl() -> None:
    """Windows: laat ``tempfile.mkdtemp`` de rechten van ``.tmp`` overnemen.

    Sinds Python 3.14 geeft ``os.mkdir(path, 0o700)`` de map een expliciete
    DACL die alleen de gebruiker toestaat. Een sandbox-token (met een eigen
    capability-SID) valt dan buiten de DACL en kan er niets in schrijven.
    Daarom roepen we ``os.mkdir`` zonder mode aan, zodat de map de ACL van
    ``.tmp`` erft.
    """
    if os.name != "nt":
        return
    original_mkdtemp = tempfile.mkdtemp
    lock = threading.Lock()

    def _mkdtemp(suffix=None, prefix=None, dir=None):
        real_mkdir = os.mkdir

        def _mkdir(path, mode=0o777, *args, **kwargs):
            return real_mkdir(path, *args, **kwargs)

        with lock:
            os.mkdir = _mkdir
            try:
                return original_mkdtemp(suffix, prefix, dir)
            finally:
                os.mkdir = real_mkdir

    tempfile.mkdtemp = _mkdtemp


def setup() -> Path:
    TMP_DIR.mkdir(exist_ok=True)
    tempfile.tempdir = str(TMP_DIR)
    os.environ["TEMP"] = str(TMP_DIR)
    os.environ["TMP"] = str(TMP_DIR)
    _allow_inherited_acl()
    return TMP_DIR


setup()
