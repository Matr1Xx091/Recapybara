"""Runs the assistant's matplotlib code and returns PNG pictures.

The code runs in a separate process of the program itself (`--pyplot in.py out_dir`, in the exe the unpacked
files are reused, so it starts in 1-2 s), with a time limit. It is meant for drawing only: imports are limited to
math and plotting modules, files, the network, processes and Python internals are not reachable from it.
Pictures come out in the dark style of the answer panel.
"""
from __future__ import annotations

import ast
import base64
import hashlib
import json
import os
import sys
import tempfile
from pathlib import Path

from PySide6.QtCore import QObject, QProcess, QTimer, Signal

TIME_LIMIT_MS = 30_000
ALLOWED_MODULES = {
    "math", "cmath", "random", "statistics", "fractions", "decimal", "itertools", "functools", "collections",
    "numpy", "matplotlib", "mpl_toolkits", "datetime", "string", "textwrap", "colorsys", "operator", "typing",
    "dataclasses", "enum", "heapq", "bisect", "copy", "re",
}
FORBIDDEN_NAMES = {
    "open", "eval", "exec", "compile", "__import__", "globals", "locals", "vars", "getattr", "setattr", "delattr",
    "input", "breakpoint", "exit", "quit", "help", "memoryview", "__builtins__", "__loader__", "__spec__",
}
FORBIDDEN_ATTRS = {  # numpy/matplotlib file and system access
    "save", "savez", "savez_compressed", "savetxt", "load", "loadtxt", "genfromtxt", "fromfile", "tofile", "memmap",
    "ctypeslib", "DataSource", "savefig", "imsave", "imread", "system", "popen", "rc_file", "rcParamsDefault",
    "f2py", "testing", "show", "lib", "distutils", "dump", "dumps",
}

PALETTE = ["#7c8cff", "#5fe0a0", "#ffb86b", "#ff7b9c", "#59c7ff", "#c792ea", "#f6d55c", "#9aa4b2"]
CARD = "#12151b"


def check(code: str) -> str | None:
    """None when the code only draws; otherwise why it was not run."""
    try:
        tree = ast.parse(code)
    except SyntaxError as e:
        return f"Ошибка в коде Python (строка {e.lineno}): {e.msg}"
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for a in node.names:
                if a.name.split(".")[0] not in ALLOWED_MODULES:
                    return f"Модуль «{a.name}» не разрешён: код только рисует (numpy, matplotlib, math)."
        elif isinstance(node, ast.ImportFrom):
            if node.level or not node.module or node.module.split(".")[0] not in ALLOWED_MODULES:
                return f"Модуль «{node.module}» не разрешён: код только рисует (numpy, matplotlib, math)."
        elif isinstance(node, ast.Name) and node.id in FORBIDDEN_NAMES:
            return f"«{node.id}» в коде рисунка не разрешён."
        elif isinstance(node, ast.Attribute):
            if node.attr.startswith("_"):
                return "Служебные атрибуты (с «_») в коде рисунка не разрешены."
            if node.attr in FORBIDDEN_ATTRS:
                if node.attr in ("show", "savefig"):
                    continue  # harmless: replaced by our own saving
                return f"«.{node.attr}» в коде рисунка не разрешён."
    return None


# ---------------------------------------------------------------- child process
def _style():
    import matplotlib
    matplotlib.use("Agg")
    from cycler import cycler
    import matplotlib.pyplot as plt
    text, muted, grid, axis = "#e8eaee", "#a3aab8", "#262b36", "#4a5262"
    plt.rcParams.update({
        "figure.facecolor": CARD, "axes.facecolor": CARD, "savefig.facecolor": CARD, "figure.edgecolor": CARD,
        "axes.edgecolor": axis, "axes.labelcolor": text, "axes.titlecolor": text, "text.color": text,
        "xtick.color": muted, "ytick.color": muted, "grid.color": grid, "axes.grid": True, "grid.linewidth": 0.8,
        "axes.prop_cycle": cycler(color=PALETTE), "axes.spines.top": False, "axes.spines.right": False,
        "legend.facecolor": "#1b1f27", "legend.edgecolor": "#2f3542", "legend.framealpha": 0.95,
        "font.family": ["Segoe UI", "DejaVu Sans"], "font.size": 11, "axes.titlesize": 13, "axes.titleweight": "bold",
        "lines.linewidth": 2.2, "figure.figsize": (7.2, 4.4), "figure.dpi": 100, "image.cmap": "viridis",
        "axes.titlepad": 10, "patch.edgecolor": CARD, "boxplot.boxprops.color": text, "boxplot.whiskerprops.color": muted,
        "boxplot.capprops.color": muted, "boxplot.medianprops.color": PALETTE[2], "hatch.color": muted,
        "axes3d.grid": True, "axes.axisbelow": True,
    })
    return plt


def _darken(fig) -> None:
    """Code that set white backgrounds itself still gets the dark look."""
    from matplotlib.colors import to_rgba

    def light(c) -> bool:
        try:
            r, g, b, a = to_rgba(c)
        except (ValueError, TypeError):
            return False
        return a > 0 and 0.2126 * r + 0.7152 * g + 0.0722 * b > 0.85

    if light(fig.get_facecolor()):
        fig.set_facecolor(CARD)
    for ax in fig.get_axes():
        if light(ax.get_facecolor()):
            ax.set_facecolor(CARD)
        for axis in ("xaxis", "yaxis", "zaxis"):
            a = getattr(ax, axis, None)
            if a is not None and hasattr(a, "set_pane_color"):
                a.set_pane_color((0.11, 0.12, 0.15, 1.0))
        for t in ax.texts + [ax.title, ax.xaxis.label, ax.yaxis.label]:
            try:
                r, g, b, _ = to_rgba(t.get_color())
                if 0.2126 * r + 0.7152 * g + 0.0722 * b < 0.2:
                    t.set_color("#e8eaee")
            except (ValueError, TypeError):
                pass


def _to_spec(fig) -> list | None:
    """A figure of plain 2D axes (lines, points, bars, fills, guide lines, notes) as ```plot specs, one per axes,
    so the answer shows live charts with hover readouts and zoom. Anything they can't express: None (image)."""
    axes = [a for a in fig.get_axes() if a.get_visible() and a.get_label() != "<colorbar>"]
    if not axes or len(axes) > 4:
        return None
    specs = [_axes_spec(ax) for ax in axes]
    if any(sp is None for sp in specs):
        return None
    sup = fig._suptitle.get_text() if getattr(fig, "_suptitle", None) else ""
    if sup:
        specs[0]["title"] = sup + (" · " + specs[0]["title"] if specs[0].get("title") else "")
    if len(specs) > 1:
        for sp in specs:
            sp["aspect"] = 0.42
    return specs


def _axes_spec(ax) -> dict | None:
    import numpy as np
    from matplotlib.collections import PathCollection, PolyCollection
    from matplotlib.colors import to_hex
    from matplotlib.container import BarContainer, ErrorbarContainer
    from matplotlib.lines import Line2D
    from matplotlib.patches import Rectangle
    from matplotlib.text import Annotation

    if ax.name != "rectilinear" or ax.get_xscale() != "linear" or ax.get_yscale() != "linear" or ax.images:
        return None
    if any(isinstance(c, ErrorbarContainer) for c in ax.containers):
        return None

    def color(c, fallback):
        try:
            return to_hex(c)
        except (ValueError, TypeError):
            return fallback

    def label(obj) -> str:
        t = obj.get_label() or ""
        return "" if t.startswith("_") else t

    def thin(xs, ys, limit=1500):
        pts = [[float(x), float(y)] if np.isfinite(x) and np.isfinite(y) else None for x, y in zip(xs, ys)]
        if len(pts) > limit:
            step = len(pts) / limit
            pts = [pts[int(i * step)] for i in range(limit)] + [pts[-1]]
        return pts

    series, marks, fills = [], [], []
    bar_rects = set()
    bars = [c for c in ax.containers if isinstance(c, BarContainer)]
    for c in bars:
        bar_rects.update(id(p) for p in c.patches)
    for line in ax.get_lines():
        if not line.get_visible():
            continue
        xs, ys = np.asarray(line.get_xdata(), float), np.asarray(line.get_ydata(), float)
        if line.get_transform() != ax.transData:  # axhline / axvline
            if len(ys) and np.allclose(ys, ys[0]):
                marks.append({"y": float(ys[0]), "label": label(line), "color": color(line.get_color(), None)})
            elif len(xs) and np.allclose(xs, xs[0]):
                marks.append({"x": float(xs[0]), "label": label(line), "color": color(line.get_color(), None)})
            else:
                return None
            continue
        ls, marker = line.get_linestyle(), line.get_marker()
        s = {"label": label(line), "color": color(line.get_color(), PALETTE[len(series) % 8]),
             "points": thin(xs, ys), "width": max(1.2, min(4.0, float(line.get_linewidth())))}
        if ls in ("None", "", " ", "none"):
            if marker in (None, "None", "", " ", "none"):
                continue
            s["type"] = "scatter"
        else:
            s["type"] = "line"
            if ls not in ("-", "solid"):
                s["dash"] = True
        series.append(s)
    for col in ax.collections:
        if not col.get_visible():
            continue
        if isinstance(col, PathCollection):
            off = col.get_offsets()
            fc = col.get_facecolor()
            series.append({"label": label(col), "type": "scatter", "points": thin(off[:, 0], off[:, 1], 3000),
                           "color": color(fc[0], PALETTE[len(series) % 8]) if len(fc) else PALETTE[len(series) % 8]})
        elif isinstance(col, PolyCollection):
            fills.append(col)  # fill_between: shaded area, drawn as an area series under its line
        else:
            return None
    for poly in fills:
        paths = poly.get_paths()
        if len(paths) != 1:
            return None
        v = paths[0].vertices
        n = len(v) // 2
        if n < 2:
            return None
        top = v[1:n + 1] if len(v) > 2 * n else v[:n]
        series.append({"label": label(poly), "type": "area", "points": thin(top[:, 0], top[:, 1]),
                       "color": color(poly.get_facecolor()[0][:3], PALETTE[len(series) % 8]), "width": 0.01})
    for p in ax.patches:
        if id(p) not in bar_rects and p.get_visible() and not isinstance(p, Rectangle):
            return None
    spec: dict = {}
    if bars:
        if series:
            return None  # bars mixed with lines: keep the picture
        first = bars[0].patches
        centers = [r.get_x() + r.get_width() / 2 for r in first]
        ticks = {round(float(t), 6): lab.get_text() for t, lab in zip(ax.get_xticks(), ax.get_xticklabels())}
        labels = [ticks.get(round(c, 6)) or (f"{c:g}") for c in centers]
        out = []
        for i, c in enumerate(bars):
            if len(c.patches) != len(first):
                return None
            out.append({"label": label(c) or (f"Ряд {i + 1}" if len(bars) > 1 else ""),
                        "color": color(c.patches[0].get_facecolor(), PALETTE[i % 8]),
                        "data": [float(r.get_height()) for r in c.patches]})
        spec.update({"type": "bar", "labels": labels, "series": out})
    else:
        if not series:
            return None
        x0, x1 = ax.get_xlim()
        y0, y1 = ax.get_ylim()
        spec.update({"series": series, "x": {"min": float(min(x0, x1)), "max": float(max(x0, x1))},
                     "y": {"min": float(min(y0, y1)), "max": float(max(y0, y1))}})
        if ax.get_aspect() == 1.0:
            spec["equal"] = True
    for t in ax.texts:
        if isinstance(t, Annotation):
            x, y = t.xy
            marks.append({"x": float(x), "y": float(y), "label": t.get_text()})
        elif t.get_transform() == ax.transData and t.get_text().strip():
            x, y = t.get_position()
            marks.append({"x": float(x), "y": float(y), "label": t.get_text(), "dot": False})
    if marks:
        spec["marks"] = [{k: v for k, v in m.items() if v not in (None, "")} for m in marks]
    title = ax.get_title()
    if title:
        spec["title"] = title
    xl, yl = ax.get_xlabel(), ax.get_ylabel()
    spec.setdefault("x", {})
    spec.setdefault("y", {})
    if xl:
        spec["x"]["label"] = xl
    if yl:
        spec["y"]["label"] = yl
    if not spec["x"]:
        del spec["x"]
    if not spec["y"]:
        del spec["y"]
    return spec


def child_main(argv: list[str]) -> int:
    """`--pyplot in.py out_dir`: run the drawing code, save every figure as fig_N.png and result.json."""
    i = argv.index("--pyplot")
    src, out = Path(argv[i + 1]), Path(argv[i + 2])
    code = src.read_text(encoding="utf-8")
    result = {"images": [], "stdout": "", "error": ""}
    import builtins
    import contextlib
    import io
    import traceback
    reason = check(code)
    if reason:
        result["error"] = reason
        (out / "result.json").write_text(json.dumps(result, ensure_ascii=False), encoding="utf-8")
        return 0
    plt = _style()
    import matplotlib
    import matplotlib.figure
    import matplotlib.style
    noop = lambda *a, **k: None  # noqa: E731
    real_savefig = matplotlib.figure.Figure.savefig
    # the code must not write files or switch the look: saving and showing are ours
    plt.show = plt.savefig = matplotlib.use = noop
    plt.style.use = matplotlib.style.use = noop
    matplotlib.figure.Figure.show = matplotlib.figure.Figure.savefig = noop

    real_import = builtins.__import__

    def guarded_import(name, globals=None, locals=None, fromlist=(), level=0):
        if level == 0 and name.split(".")[0] not in ALLOWED_MODULES and globals is not None \
                and globals.get("__name__") == "__recapybara_plot__":
            raise ImportError(f"Модуль «{name}» не разрешён")
        return real_import(name, globals, locals, fromlist, level)

    safe = {k: getattr(builtins, k) for k in dir(builtins) if k not in FORBIDDEN_NAMES and not k.startswith("_")}
    safe["__import__"] = guarded_import
    safe["__build_class__"] = builtins.__build_class__
    env = {"__name__": "__recapybara_plot__", "__builtins__": safe}
    buf = io.StringIO()
    os.chdir(out)
    try:
        with contextlib.redirect_stdout(buf), contextlib.redirect_stderr(buf):
            exec(compile(code, "рисунок.py", "exec"), env)
    except BaseException as e:  # noqa: BLE001 - the user sees the message
        tb = traceback.extract_tb(e.__traceback__)
        line = next((f.lineno for f in reversed(tb) if f.filename == "рисунок.py"), None)
        result["error"] = f"Ошибка в коде Python{f' (строка {line})' if line else ''}: {type(e).__name__}: {e}"[:400]
    result["stdout"] = buf.getvalue()[-4000:]
    result["specs"] = []
    for n, num in enumerate(plt.get_fignums()[:6]):
        fig = plt.figure(num)
        try:
            spec = _to_spec(fig)
        except Exception:  # noqa: BLE001 - anything unusual: the picture is shown as an image
            spec = None
        result["specs"].append(spec)
        _darken(fig)
        path = out / f"fig_{n}.png"
        real_savefig(fig, path, dpi=150, bbox_inches="tight", pad_inches=0.18)
        result["images"].append(path.name)
    (out / "result.json").write_text(json.dumps(result, ensure_ascii=False), encoding="utf-8")
    return 0


# ---------------------------------------------------------------- parent side
def _command(src: Path, out: Path) -> tuple[str, list[str]]:
    if getattr(sys, "frozen", False):
        return sys.executable, ["--pyplot", str(src), str(out)]
    exe = sys.executable
    if exe.lower().endswith("pythonw.exe"):
        exe = exe[:-5] + ".exe"
    main = Path(__file__).resolve().parents[2] / "main.py"
    return exe, [str(main), "--pyplot", str(src), str(out)]


class PyPlotRunner(QObject):
    """One job at a time; results are cached by the code text (re-renders and the PDF export reuse them)."""
    done = Signal(str, dict)  # key, {"images": [base64 png], "stdout", "error"}

    def __init__(self, parent=None):
        super().__init__(parent)
        self.cache: dict[str, dict] = {}
        self._codes: dict[str, str] = {}  # digest -> code text
        self._queue: list[tuple[str, str]] = []
        self._proc: QProcess | None = None
        self._job: tuple[str, str, Path] | None = None
        self._timer = QTimer(self, singleShot=True, interval=TIME_LIMIT_MS)
        self._timer.timeout.connect(self._timeout)

    @staticmethod
    def digest(code: str) -> str:
        return hashlib.sha1(code.strip().encode("utf-8")).hexdigest()

    def run(self, key: str, code: str) -> None:
        res = self.cache.get(self.digest(code))
        if res is not None:
            QTimer.singleShot(0, lambda: self.done.emit(key, res))
            return
        reason = check(code)
        if reason:
            res = {"images": [], "stdout": "", "error": reason}
            self.cache[self.digest(code)] = res
            self._codes[self.digest(code)] = code.strip()
            QTimer.singleShot(0, lambda: self.done.emit(key, res))
            return
        self._queue.append((key, code))
        self._next()

    def _next(self) -> None:
        if self._proc is not None or not self._queue:
            return
        key, code = self._queue.pop(0)
        out = Path(tempfile.mkdtemp(prefix="recapybara_plot_"))
        src = out / "code.py"
        src.write_text(code, encoding="utf-8")
        self._job = (key, code, out)
        p = QProcess(self)
        exe, args = _command(src, out)
        env = p.processEnvironment()
        if env.isEmpty():
            from PySide6.QtCore import QProcessEnvironment
            env = QProcessEnvironment.systemEnvironment()
        env.insert("PYTHONIOENCODING", "utf-8")
        p.setProcessEnvironment(env)
        p.setWorkingDirectory(str(out))
        p.finished.connect(self._finished)
        p.errorOccurred.connect(lambda _e: self._finished(-1, None))
        self._proc = p
        self._timer.start()
        p.start(exe, args)

    def _timeout(self) -> None:
        if self._proc is not None:
            self._proc.kill()
            self._finish({"images": [], "stdout": "", "error": "Код рисовал дольше 30 секунд и был остановлен."})

    def _finished(self, _code=0, _status=None) -> None:
        if self._job is None:
            return
        out = self._job[2]
        res = {"images": [], "stdout": "", "error": ""}
        try:
            data = json.loads((out / "result.json").read_text(encoding="utf-8"))
            res["stdout"], res["error"] = data.get("stdout", ""), data.get("error", "")
            res["specs"] = data.get("specs", [])
            for name in data.get("images", []):
                res["images"].append(base64.b64encode((out / name).read_bytes()).decode("ascii"))
        except (OSError, ValueError):
            err = bytes(self._proc.readAllStandardError()).decode("utf-8", "replace").strip() if self._proc else ""
            res["error"] = "Не удалось выполнить код рисунка." + (f" {err.splitlines()[-1]}" if err else "")
        self._finish(res)

    def _finish(self, res: dict) -> None:
        self._timer.stop()
        key, code, out = self._job
        self._job = None
        if self._proc is not None:
            self._proc.deleteLater()
            self._proc = None
        for f in out.glob("*"):
            try:
                f.unlink()
            except OSError:
                pass
        try:
            out.rmdir()
        except OSError:
            pass
        if res["images"] or not res["error"].startswith("Не удалось"):
            self.cache[self.digest(code)] = res
        self._codes[self.digest(code)] = code.strip()
        self.done.emit(key, res)
        self._next()

    def preload(self) -> dict[str, dict]:
        """{code text: result} for pages that can't ask (the PDF export)."""
        return {self._codes[d]: r for d, r in self.cache.items() if d in self._codes}


_runner: PyPlotRunner | None = None


def runner() -> PyPlotRunner:
    global _runner
    if _runner is None:
        _runner = PyPlotRunner()
    return _runner
