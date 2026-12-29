"""QT container entry. No database handles or scheduler exist at switch time."""

from pathlib import Path

from app.services.qt_transfer import ROOT, activate, mounted

if (ROOT / "switch.json").exists():
    if not mounted():
        raise RuntimeError("missing QT transfer mount")
    activate(Path("/app/data"))

from app.main import app as app
