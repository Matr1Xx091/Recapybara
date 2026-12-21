import os
import sys
from pathlib import Path

from recapybara.core.paths import FROZEN, app_root, resource

APP_NAME = "Recapybara 2.3"


def setup_cuda_dll_paths() -> None:
    """Makes cuBLAS (and cuDNN, if installed) from the nvidia-* pip packages or the PyInstaller bundle loadable."""
    roots = []
    if FROZEN:
        roots.append(Path(sys._MEIPASS) / "nvidia")
    try:
        import nvidia  # namespace package from nvidia-cublas-cu12 / nvidia-cudnn-cu12
        roots.extend(Path(p) for p in nvidia.__path__)
    except ImportError:
        pass
    dirs = []
    for root in roots:
        for sub in ("cublas", "cudnn", "cuda_nvrtc", "cuda_runtime"):
            d = root / sub / "bin"
            if d.is_dir() and str(d) not in dirs:
                dirs.append(str(d))
    for d in dirs:
        os.add_dll_directory(d)
    if dirs:
        os.environ["PATH"] = os.pathsep.join(dirs + [os.environ.get("PATH", "")])


def setup_environment() -> None:
    setup_cuda_dll_paths()
    # Whisper models live next to the program instead of the user profile on drive C
    os.environ.setdefault("HF_HOME", str(app_root() / "models"))
    os.environ.setdefault("HF_HUB_DISABLE_SYMLINKS_WARNING", "1")


def selftest() -> int:
    """Recapybara.exe --selftest: writes a diagnostics report to %APPDATA%\\Recapybara\\selftest.txt."""
    import time
    import traceback

    import numpy as np

    from recapybara.core.settings import Settings, app_dir

    lines = [f"Папка программы: {app_root()}"]
    try:
        from recapybara.audio.capture import list_devices
        outs, ins = list_devices()
        lines.append("Выходы (loopback): " + "; ".join(("*" if d.is_default else "") + d.name for d in outs))
        lines.append("Микрофоны: " + "; ".join(("*" if d.is_default else "") + d.name for d in ins))
        from recapybara.claude import cli
        lines.append("Claude Code: " + " | ".join(cli.check_status()))
        st = Settings.load()
        lines.append(f"Распознавание по порядку: {' → '.join(st.stt_chain())}")
        if st.groq_api_key:
            from recapybara.audio.groq_stt import GroqClient, GroqError
            try:
                lines.append(f"Groq ({st.groq_model}): {GroqClient(st.groq_api_key, st.groq_model).check()}")
            except GroqError as e:
                lines.append(f"Groq: {e}")
        else:
            lines.append("Groq: ключ не указан")
        lines.append(f"Ассистент: {st.llm_provider}")
        if st.gemini_api_key:
            from recapybara.claude.gemini import check_key
            ok, text, models = check_key(st.gemini_api_key)
            lines.append(f"Gemini: {text}" + (f" · выбрана {st.gemini_model}"
                                             f"{'' if st.gemini_model in [m for m, _ in models] else ' (НЕТ в списке)'}"
                                             if ok else ""))
        else:
            lines.append("Gemini: ключ не указан")
        import ctranslate2
        from faster_whisper import WhisperModel
        lines.append(f"CUDA устройств: {ctranslate2.get_cuda_device_count()}")
        name = Settings.load().whisper_model
        model = WhisperModel(name, device="cuda", compute_type="int8_float16")
        t = time.time()
        segments, _ = model.transcribe(np.zeros(16000 * 5, dtype=np.float32), language="ru")
        list(segments)
        lines.append(f"Whisper {name} на GPU: OK, {time.time() - t:.2f} с")
    except Exception:  # noqa: BLE001
        lines.append("ОШИБКА:\n" + traceback.format_exc())
    (app_dir() / "selftest.txt").write_text("\n".join(lines), encoding="utf-8")
    return 0


def extra_styles() -> str:
    check = resource("assets", "check.svg").as_posix()
    partial = resource("assets", "partial.svg").as_posix()
    return (f"QCheckBox::indicator:checked, QTreeWidget::indicator:checked {{ image: url({check}); }}"
            f"QTreeWidget::indicator:indeterminate {{ image: url({partial}); }}")


def create_app():
    import PySide6.QtWebEngineWidgets  # noqa: F401 - must be imported before QApplication exists
    from PySide6.QtCore import Qt
    from PySide6.QtGui import QFont
    from PySide6.QtWidgets import QApplication

    from recapybara.ui.theme import STYLESHEET

    QApplication.setHighDpiScaleFactorRoundingPolicy(Qt.HighDpiScaleFactorRoundingPolicy.PassThrough)
    app = QApplication.instance() or QApplication(sys.argv)
    app.setApplicationName(APP_NAME)
    app.setQuitOnLastWindowClosed(False)
    app.setStyle("Fusion")
    app.setFont(QFont("Segoe UI Variable Text", 10))
    app.setStyleSheet(STYLESHEET + extra_styles())
    from recapybara.ui import popups
    app._popup_styler = popups.install(app)
    return app


def main() -> int:
    if "--pyplot" in sys.argv:  # a drawing job from the answer panel (core/pyplot.py), no window
        from recapybara.core.pyplot import child_main
        return child_main(sys.argv)
    setup_environment()
    if "--selftest" in sys.argv:
        return selftest()
    app = create_app()

    from recapybara.core.settings import Settings
    from recapybara.ui.main_window import MainWindow

    window = MainWindow(Settings.load())
    window.show()
    return app.exec()
