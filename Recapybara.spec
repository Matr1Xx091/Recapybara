# PyInstaller spec: one-file Recapybara.exe with cuBLAS for Whisper on GPU and Qt WebEngine for formulas.
import importlib.util
from pathlib import Path

from PyInstaller.utils.hooks import collect_data_files, collect_dynamic_libs

binaries = collect_dynamic_libs("ctranslate2")
spec = importlib.util.find_spec("nvidia.cublas")
if spec and spec.submodule_search_locations:
    cublas_bin = Path(list(spec.submodule_search_locations)[0]) / "bin"
    for name in ("cublas64_12.dll", "cublasLt64_12.dll"):
        if (cublas_bin / name).exists():
            binaries.append((str(cublas_bin / name), "nvidia/cublas/bin"))

datas = (collect_data_files("faster_whisper") + collect_data_files("docx") + collect_data_files("pptx")
         + [("recapybara/assets", "assets")])

a = Analysis(
    ["main.py"],
    binaries=binaries,
    datas=datas,
    hiddenimports=["docx", "pptx", "pypdf", "matplotlib.backends.backend_agg", "mpl_toolkits.mplot3d",
                   "websockets.sync.client"],
    excludes=["torch", "tkinter", "scipy", "pandas",
              "PySide6.QtQuick3D", "PySide6.QtMultimedia", "PySide6.Qt3DCore", "PySide6.QtCharts",
              "PySide6.QtDataVisualization", "PySide6.QtGraphs", "PySide6.QtBluetooth", "PySide6.QtSensors"],
)
pyz = PYZ(a.pure)
exe = EXE(
    pyz,
    a.scripts,
    a.binaries,
    a.datas,
    name="Recapybara 2.3",
    console=False,
    icon="recapybara/assets/icon.ico",
    upx=False,
)
