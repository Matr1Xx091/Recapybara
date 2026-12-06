import sys
from pathlib import Path

FROZEN = getattr(sys, "frozen", False)


def app_root() -> Path:
    """Folder with Recapybara.exe (or the project root when run from sources): materials, transcripts, models."""
    return Path(sys.executable).resolve().parent if FROZEN else Path(__file__).resolve().parents[2]


def resource(*parts: str) -> Path:
    """Bundled read-only files (recapybara/assets/...)."""
    base = Path(sys._MEIPASS) if FROZEN else Path(__file__).resolve().parents[1]
    return base.joinpath(*parts)
