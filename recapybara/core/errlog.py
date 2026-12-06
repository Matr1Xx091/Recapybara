"""errors.log next to settings.json: failures of the online services (Gemini, Groq), to see what really happened."""
import threading
import time
from pathlib import Path

_lock = threading.Lock()
MAX_BYTES = 300_000


def _path() -> Path:
    from recapybara.core.settings import Settings
    return Settings.path().parent / "errors.log"


def log_error(text: str) -> None:
    try:
        p = _path()
        with _lock:
            if p.exists() and p.stat().st_size > MAX_BYTES:
                lines = p.read_text(encoding="utf-8", errors="replace").splitlines()[-500:]
                p.write_text("\n".join(lines) + "\n", encoding="utf-8")
            with p.open("a", encoding="utf-8") as f:
                f.write(f"{time.strftime('%Y-%m-%d %H:%M:%S')}  {text}\n")
    except Exception:  # noqa: BLE001 - logging must never break the program
        pass
