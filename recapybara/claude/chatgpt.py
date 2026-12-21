"""ChatGPT by the user's subscription (Plus and up) through OpenAI Codex: `codex app-server` over stdio.

ChatGPTSession has the same signals, states and methods as ClaudeSession, so the window, the formula formatter and
the usage card work with it. One app-server process per session keeps the dialog (a Codex thread): materials go in
the first (warm-up) turn, answers stream token by token, an answer can be interrupted, and a new thread starts when
the context grows. Codex is an agent: here it gets our own instructions, a read-only sandbox in an empty folder,
no approvals, no MCP servers and no apps, so it simply answers.
"""
import base64
import glob
import json
import os
import queue
import re
import shutil
import subprocess
import tempfile
import threading
import time
from pathlib import Path

from PySide6.QtCore import QObject, Signal

from recapybara.claude.session import BUSY, ERROR, OFF, READY, STARTING, WARMING

CREATE_NO_WINDOW = 0x08000000
CREATE_NEW_CONSOLE = 0x00000010
CONTEXT_RESET_EXTRA = 70_000
CODEX_OVERHEAD = 10_000  # Codex adds its tool definitions to every turn: not part of our dialog
DEFAULT_MODEL = "gpt-6.1-terra"
FORMULA_MODEL = "gpt-6-luna"
EFFORTS = {"low": "low", "medium": "medium", "high": "high"}
# features of the Codex app that a plain question-answer chat does not need (fewer tokens, nothing to start)
DISABLE = ("apps", "browser_use", "browser_use_external", "computer_use", "plugins")
QUIET = ("-c", "mcp_servers={}", "-c", "notify=[]")

INSTALL_HELP = (
    "Codex не найден. ChatGPT работает через Codex от OpenAI:\n"
    "1) Установите приложение Codex для Windows (chatgpt.com/codex) или в PowerShell: npm i -g @openai/codex\n"
    "2) Войдите в аккаунт ChatGPT с подпиской (кнопка «Войти» или codex login).\n"
    "3) Нажмите «Проверить»."
)
LOGIN_HELP = ("Codex не авторизован. Нажмите «Войти»: откроется браузер, войдите в аккаунт ChatGPT с подпиской, "
              "затем нажмите «Проверить».")
PLAN_NAMES = {"plus": "Plus", "pro": "Pro", "prolite": "Pro Lite", "promax": "Pro Max", "go": "Go", "free": "Free",
              "team": "Team", "business": "Business", "enterprise": "Enterprise", "edu": "Edu"}


# ---------- finding Codex ----------
def _version_key(path: str) -> tuple:
    m = re.search(r"OpenAI\.Codex_([\d.]+)_", path)
    return tuple(int(x) for x in m.group(1).split(".")) if m else ()


def find_codex() -> str | None:
    """codex on PATH (npm / standalone install), else the CLI inside the Codex desktop app (newest version)."""
    for name in ("codex", "codex.cmd", "codex.exe"):
        found = shutil.which(name)
        if found:
            return found
    for cand in (Path(os.environ.get("APPDATA", "")) / "npm" / "codex.cmd",
                 Path(os.environ.get("LOCALAPPDATA", "")) / "Programs" / "codex" / "codex.exe",
                 Path.home() / ".codex" / "bin" / "codex.exe"):
        if cand.is_file():
            return str(cand)
    found = [p for p in _desktop_app_clis() if os.path.isfile(p)]
    if found:
        return max(found, key=_version_key)
    return None


def _desktop_app_clis() -> list[str]:
    """The Codex app is a Store package: WindowsApps cannot be listed, but the package registry names its folder.
    The app also writes its CLI path into ~/.codex/config.toml (may point to an older version after an update)."""
    out = []
    try:
        import winreg
        base = r"Software\Classes\Local Settings\Software\Microsoft\Windows\CurrentVersion\AppModel\Repository\Packages"
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, base) as k:
            i = 0
            while True:
                try:
                    name = winreg.EnumKey(k, i)
                except OSError:
                    break
                i += 1
                if not name.startswith("OpenAI.Codex_"):
                    continue
                try:
                    with winreg.OpenKey(k, name) as sk:
                        root = winreg.QueryValueEx(sk, "PackageRootFolder")[0]
                    out.append(os.path.join(root, "app", "resources", "codex.exe"))
                except OSError:
                    continue
    except (ImportError, OSError):
        pass
    try:
        cfg = (Path.home() / ".codex" / "config.toml").read_text(encoding="utf-8", errors="replace")
        out += [m.replace("\\\\", "\\") for m in re.findall(r"CODEX_CLI_PATH\s*=\s*['\"]([^'\"]+codex\.exe)", cfg)]
    except OSError:
        pass
    apps = os.path.join(os.environ.get("ProgramFiles", r"C:\Program Files"), "WindowsApps")
    out += glob.glob(os.path.join(apps, "OpenAI.Codex_*", "app", "resources", "codex.exe"))
    return out


def _server_args(exe: str, minimal: bool = False) -> list[str]:
    args = [exe, "app-server", "--stdio"]
    if not minimal:
        args += list(QUIET)
        for f in DISABLE:
            args += ["--disable", f]
    return args


def limits_info(rl: dict | None) -> dict | None:
    """Codex rate limits -> the same shape as Claude's rate_limit_info (unifiedWindows five_hour / seven_day)."""
    if not isinstance(rl, dict):
        return None
    windows = {}
    reached = rl.get("rateLimitReachedType")
    for key, name in (("primary", "five_hour"), ("secondary", "seven_day")):
        w = rl.get(key)
        if not isinstance(w, dict) or w.get("usedPercent") is None:
            continue
        mins = int(w.get("windowDurationMins") or 0)
        if mins:  # name the window by its real length (Plus: 300 min and a week)
            name = "five_hour" if mins <= 600 else "seven_day"
        used = float(w["usedPercent"]) / 100
        windows[name] = {"utilization": used, "resetsAt": w.get("resetsAt"),
                         "status": "rejected" if used >= 1.0 or (reached and used >= 0.99) else "allowed",
                         "minutes": mins}
    if not windows:
        return None
    return {"unifiedWindows": windows, "plan": rl.get("planType") or ""}


def classify_error(text: str, info=None) -> str:
    code = info if isinstance(info, str) else (next(iter(info)) if isinstance(info, dict) and info else "")
    t = f"{code} {text}".lower()
    if code == "unauthorized" or any(k in t for k in ("401", "not logged in", "login", "unauthorized", "auth")):
        return LOGIN_HELP
    if code in ("usageLimitExceeded", "rateLimitExceeded") or any(
            k in t for k in ("usage limit", "rate limit", "429", "limit reached", "try again at")):
        return "Достигнут лимит подписки ChatGPT.\n" + text.strip()[:300]
    if code == "serverOverloaded" or "overloaded" in t:
        return "Серверы ChatGPT перегружены. Попробуйте ещё раз или выберите другую модель."
    if code == "modelNotFound" or "model" in t and ("not found" in t or "not supported" in t or "does not exist" in t):
        return "Выбранная модель ChatGPT недоступна для вашей подписки. Выберите другую в настройках."
    if code == "contextWindowExceeded" or "context" in t and ("exceed" in t or "too long" in t):
        return "Слишком много данных для ChatGPT: уберите часть материалов или уменьшите число минут транскрипта."
    if code in ("httpConnectionFailed", "responseStreamConnectionFailed", "responseStreamDisconnected") or any(
            k in t for k in ("network", "connection", "timed out", "dns", "offline", "stream disconnected")):
        return "Нет связи с серверами ChatGPT. Проверьте интернет и попробуйте ещё раз."
    return "Ошибка ChatGPT: " + (text.strip()[:400] or "неизвестная ошибка")


# ---------- content: Anthropic-style blocks -> Codex user input ----------
def _pdf_text(data_b64: str) -> str:
    try:
        import io

        import pypdf
        reader = pypdf.PdfReader(io.BytesIO(base64.b64decode(data_b64)))
        return "\n".join((p.extract_text() or "") for p in reader.pages)[:120_000]
    except Exception:  # noqa: BLE001 - a broken PDF must not stop the question
        return ""


def convert_blocks(blocks: list[dict], folder: Path) -> list[dict]:
    """Text stays text; pictures become files in the session folder (Codex takes local images); a PDF becomes its
    text (Codex reads no PDF)."""
    out, text = [], []

    def flush():
        if text:
            out.append({"type": "text", "text": "\n\n".join(text), "text_elements": []})
            text.clear()

    for b in blocks:
        t = b.get("type")
        if t == "text" and b.get("text"):
            text.append(b["text"])
        elif t == "image":
            src = b.get("source") or {}
            if src.get("type") == "base64" and src.get("data"):
                ext = ".png" if "png" in str(src.get("media_type", "")) else ".jpg"
                path = folder / f"img_{time.monotonic_ns()}{ext}"
                try:
                    path.write_bytes(base64.b64decode(src["data"]))
                except (OSError, ValueError):
                    continue
                flush()
                out.append({"type": "localImage", "path": str(path)})
        elif t == "document":
            src = b.get("source") or {}
            body = _pdf_text(src.get("data", "")) if src.get("type") == "base64" else ""
            title = b.get("title") or "PDF"
            text.append(f"Текст PDF «{title}»:\n{body}" if body.strip() else
                        f"(PDF «{title}» без текстового слоя: его содержимое недоступно)")
    flush()
    return out or [{"type": "text", "text": " ", "text_elements": []}]


# ---------- a short-lived app-server for checks, model lists, limits and the model test ----------
class _Rpc:
    """Blocking JSON-RPC over a codex app-server process (for background threads)."""

    def __init__(self, exe: str, cwd: str, minimal: bool = False):
        self.proc = subprocess.Popen(_server_args(exe, minimal), cwd=cwd, stdin=subprocess.PIPE,
                                     stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                     creationflags=CREATE_NO_WINDOW)
        self.q: queue.Queue = queue.Queue()
        self.n = 0
        threading.Thread(target=self._read, daemon=True).start()

    def _read(self) -> None:
        for raw in self.proc.stdout:
            try:
                self.q.put(json.loads(raw))
            except ValueError:
                continue
        self.q.put(None)

    def send(self, obj: dict) -> None:
        self.proc.stdin.write((json.dumps(obj, ensure_ascii=False) + "\n").encode("utf-8"))
        self.proc.stdin.flush()

    def call(self, method: str, params, timeout: float = 30, on_note=None):
        self.n += 1
        rid = self.n
        self.send({"jsonrpc": "2.0", "id": rid, "method": method, "params": params})
        end = time.monotonic() + timeout
        while True:
            left = end - time.monotonic()
            if left <= 0:
                raise TimeoutError(f"{method}: нет ответа за {timeout:.0f} с")
            try:
                m = self.q.get(timeout=left)
            except queue.Empty:
                continue
            if m is None:
                raise ConnectionError("Codex завершился")
            if m.get("id") == rid and "method" not in m:
                if "error" in m:
                    raise RuntimeError(str((m["error"] or {}).get("message") or m["error"]))
                return m.get("result")
            if "method" in m and "id" in m:  # a request from the server (approval): never approve anything
                self.send({"jsonrpc": "2.0", "id": m["id"], "error": {"code": -32601, "message": "not supported"}})
            elif on_note and "method" in m:
                on_note(m["method"], m.get("params") or {})

    def wait_note(self, method: str, timeout: float, on_note=None):
        end = time.monotonic() + timeout
        while True:
            left = end - time.monotonic()
            if left <= 0:
                raise TimeoutError(f"нет ответа за {timeout:.0f} с")
            try:
                m = self.q.get(timeout=left)
            except queue.Empty:
                continue
            if m is None:
                raise ConnectionError("Codex завершился")
            if "method" in m and "id" in m:
                self.send({"jsonrpc": "2.0", "id": m["id"], "error": {"code": -32601, "message": "not supported"}})
                continue
            if on_note and "method" in m:
                on_note(m["method"], m.get("params") or {})
            if m.get("method") == method:
                return m.get("params") or {}

    def init(self) -> None:
        self.call("initialize", {"clientInfo": {"name": "recapybara", "title": "Recapybara", "version": "2.3"}},
                  timeout=30)
        self.send({"jsonrpc": "2.0", "method": "initialized"})

    def close(self) -> None:
        try:
            self.proc.kill()
        except OSError:
            pass


def _open_rpc(exe: str, cwd: str) -> _Rpc:
    """With our quiet flags; an older or newer Codex that rejects one of them starts without them."""
    rpc = _Rpc(exe, cwd)
    try:
        rpc.init()
        return rpc
    except (ConnectionError, TimeoutError, RuntimeError, OSError):
        rpc.close()
    rpc = _Rpc(exe, cwd, minimal=True)
    rpc.init()
    return rpc


def probe() -> dict:
    """{state: ready | missing | unauthorized | error, text, plan, models: [[id, name]], limits, default}."""
    exe = find_codex()
    if not exe:
        return {"state": "missing", "text": INSTALL_HELP}
    cwd = tempfile.mkdtemp(prefix="recapybara_cx_")
    rpc = None
    try:
        rpc = _open_rpc(exe, cwd)
        acc = rpc.call("account/read", {}, timeout=30) or {}
        account = acc.get("account") or {}
        if not account or account.get("type") not in ("chatgpt", "chatgptAuthTokens", "apiKey"):
            return {"state": "unauthorized", "text": LOGIN_HELP}
        plan = str(account.get("planType") or "")
        models, default = [], ""
        try:
            data = (rpc.call("model/list", {}, timeout=30) or {}).get("data") or []
            for m in data:
                if m.get("hidden"):
                    continue
                models.append([m.get("id") or m.get("model"), m.get("displayName") or m.get("id")])
                if m.get("isDefault"):
                    default = m.get("id") or ""
        except (RuntimeError, TimeoutError):
            pass
        limits = None
        try:
            limits = limits_info((rpc.call("account/rateLimits/read", None, timeout=20) or {}).get("rateLimits"))
        except (RuntimeError, TimeoutError):
            pass
        if account.get("type") == "apiKey":
            text = "Готов · вход по ключу API (оплата по тарифу API, не подпиской)"
        else:
            text = f"Готов · подписка {PLAN_NAMES.get(plan, plan.capitalize() or 'ChatGPT')}"
            if plan == "free":
                text += " (бесплатный план: лимиты очень малы)"
        return {"state": "ready", "text": text, "plan": plan, "models": models, "limits": limits, "default": default}
    except (ConnectionError, TimeoutError, RuntimeError, OSError) as e:
        return {"state": "error", "text": f"Не удалось проверить Codex: {e}"}
    finally:
        if rpc:
            rpc.close()
        shutil.rmtree(cwd, ignore_errors=True)


def fetch_limits() -> dict | None:
    """Subscription windows without spending anything (Codex reads them from the account)."""
    exe = find_codex()
    if not exe:
        return None
    cwd = tempfile.mkdtemp(prefix="recapybara_cx_")
    rpc = None
    try:
        rpc = _open_rpc(exe, cwd)
        return limits_info((rpc.call("account/rateLimits/read", None, timeout=20) or {}).get("rateLimits"))
    except (ConnectionError, TimeoutError, RuntimeError, OSError):
        return None
    finally:
        if rpc:
            rpc.close()
        shutil.rmtree(cwd, ignore_errors=True)


def start_login() -> str:
    """Opens `codex login` in its own console window (it opens the browser). Returns an error text or ""."""
    exe = find_codex()
    if not exe:
        return INSTALL_HELP
    try:
        subprocess.Popen([exe, "login"], creationflags=CREATE_NEW_CONSOLE, cwd=tempfile.gettempdir())
    except OSError as e:
        return f"Не удалось запустить вход: {e}"
    return ""


def ask_once(model: str, prompt: str, system: str, effort: str = "low", timeout: float = 90) -> dict:
    """One question in a fresh thread (the model test and checks after a restart).
    {ok, error, code, answer, seconds, model_id, usage: {input, output}, limits}."""
    exe = find_codex()
    if not exe:
        return {"ok": False, "error": "Codex не установлен", "code": "missing"}
    cwd = tempfile.mkdtemp(prefix="recapybara_cx_")
    rpc = None
    out = {"ok": False, "error": "", "code": "", "answer": "", "seconds": 0.0, "model_id": model,
           "usage": {"input": 0, "output": 0}, "limits": None}
    text: list[str] = []

    def note(method, p):
        if method == "item/agentMessage/delta":
            text.append(p.get("delta") or "")
        elif method == "thread/tokenUsage/updated":
            last = (p.get("tokenUsage") or {}).get("last") or {}
            out["usage"] = {"input": int(last.get("inputTokens") or 0), "output": int(last.get("outputTokens") or 0)}
        elif method == "account/rateLimits/updated":
            out["limits"] = limits_info(p.get("rateLimits"))
        elif method == "model/rerouted":
            out["model_id"] = p.get("toModel") or p.get("model") or out["model_id"]

    try:
        rpc = _open_rpc(exe, cwd)
        th = rpc.call("thread/start", {"model": model, "cwd": cwd, "sandbox": "read-only", "approvalPolicy": "never",
                                       "ephemeral": True, "baseInstructions": system, "personality": "none"},
                      timeout=40, on_note=note)
        out["model_id"] = th.get("model") or model
        tid = th["thread"]["id"]
        t = time.monotonic()
        rpc.call("turn/start", {"threadId": tid, "effort": EFFORTS.get(effort, "low"),
                                "input": [{"type": "text", "text": prompt, "text_elements": []}]},
                 timeout=timeout, on_note=note)
        done = rpc.wait_note("turn/completed", timeout, on_note=note)
        out["seconds"] = time.monotonic() - t
        turn = done.get("turn") or {}
        if turn.get("status") != "completed":
            err = turn.get("error") or {}
            out["code"] = err.get("codexErrorInfo") if isinstance(err.get("codexErrorInfo"), str) else \
                next(iter(err.get("codexErrorInfo") or {"other": 0}))
            out["error"] = str(err.get("message") or "ответ прерван")
            return out
        if not text:  # no deltas: take the finished message
            for item in turn.get("items") or []:
                if item.get("type") == "agentMessage":
                    text.append(item.get("text") or "")
        out["answer"] = "".join(text).strip()
        out["ok"] = bool(out["answer"])
        if not out["ok"]:
            out["error"] = "Пустой ответ"
        return out
    except RuntimeError as e:
        out["error"] = str(e)
        out["code"] = "modelNotFound" if "model" in str(e).lower() else "other"
        return out
    except (ConnectionError, TimeoutError, OSError) as e:
        out["error"] = str(e)
        out["code"] = "network" if isinstance(e, TimeoutError) else "other"
        return out
    finally:
        if rpc:
            rpc.close()
        shutil.rmtree(cwd, ignore_errors=True)


# ---------- the session ----------
class ChatGPTSession(QObject):
    state_changed = Signal(str, str)
    delta = Signal(str)
    done = Signal(str, float)
    failed = Signal(str)
    cancelled = Signal()
    context_tokens = Signal(int)
    usage = Signal(str, dict)
    limits = Signal(dict)  # converted to Claude's rate_limit_info shape (five_hour / seven_day)

    _msg = Signal(int, dict)
    _closed = Signal(int, str)

    provider = "chatgpt"

    def __init__(self, parent=None):
        super().__init__(parent)
        self.model = DEFAULT_MODEL
        self.last_model = ""
        self.effort = "low"
        self.system_prompt = ""
        self.warmup: list[dict] = []
        self.materials_tokens = 0
        self.api_key = ""
        self.state = OFF
        self.detail = ""
        self.reset_at: int | None = None
        self.dialog = 0
        self.asked = 0
        self.prefix_provider = None
        self._gen = 0
        self._proc: subprocess.Popen | None = None
        self._writer_q: queue.Queue | None = None
        self._workdir: Path | None = None
        self._minimal = False
        self._initialized = False
        self._next_id = 0
        self._calls: dict[int, str] = {}  # request id -> method
        self._thread_id = ""
        self._turn: str | None = None  # warmup | question | None
        self._turn_id = ""
        self._pending: list[dict] | None = None
        self._interrupting = False
        self._text = ""
        self._item = ""
        self._item_has_delta = False
        self._started_at = 0.0
        self._last_usage: dict = {}
        self._reset_after_turn = False
        self._retry_note = ""
        self._msg.connect(self._on_msg)
        self._closed.connect(self._on_closed)

    # ---------- public (same as ClaudeSession) ----------
    def configure(self, model: str, effort: str, system_prompt: str, warmup: list[dict], materials_tokens: int,
                  api_key: str | None = None) -> None:
        changed = (model, effort, system_prompt, warmup) != (self.model, self.effort, self.system_prompt, self.warmup)
        self.model, self.effort, self.system_prompt = model or DEFAULT_MODEL, effort, system_prompt
        self.warmup, self.materials_tokens = warmup, materials_tokens
        if changed and self.state != OFF:
            self.restart()

    def start(self) -> None:
        self._spawn()

    def restart(self) -> None:
        """A new dialog: a new thread in the running process (fast), or a new process if it is gone."""
        pending = self._pending
        if self._proc is not None and self._proc.poll() is None and self._initialized:
            if self._turn == "question" and self._turn_id:
                self._call("turn/interrupt", {"threadId": self._thread_id, "turnId": self._turn_id})
            self._gen_turn_reset()
            self._new_thread()
        else:
            self._kill()
            self._spawn()
        self._pending = pending

    def ask(self, content: list[dict]) -> None:
        if self.state in (OFF, ERROR) or self._proc is None or self._proc.poll() is not None:
            self._kill()
            self._spawn()
            if self.state == ERROR:
                self.failed.emit(self.detail)
                return
        if self._turn is None and self.state == READY:
            self._send_question(content)
            return
        self._pending = content
        if self._turn == "question":
            self._interrupt()
        elif self.state == WARMING:
            self._set_state(self.state, "дочитывает материалы, вопрос отправится следом")

    def cancel(self) -> None:
        self._pending = None
        if self._turn == "question":
            self._interrupt()
            self.cancelled.emit()

    def shutdown(self) -> None:
        self._pending = None
        self._kill()
        self._set_state(OFF, "")

    # ---------- process ----------
    def _set_state(self, state: str, detail: str = "") -> None:
        self.state, self.detail = state, detail
        self.state_changed.emit(state, detail)

    def _spawn(self) -> None:
        exe = find_codex()
        if not exe:
            self._set_state(ERROR, INSTALL_HELP)
            return
        self._gen += 1
        gen = self._gen
        self._workdir = Path(tempfile.mkdtemp(prefix="recapybara_cx_"))
        try:
            proc = subprocess.Popen(_server_args(exe, self._minimal), cwd=self._workdir, stdin=subprocess.PIPE,
                                    stdout=subprocess.PIPE, stderr=subprocess.PIPE, creationflags=CREATE_NO_WINDOW)
        except OSError as e:
            self._set_state(ERROR, f"Не удалось запустить Codex: {e}")
            return
        self._proc = proc
        self._initialized = False
        self._calls = {}
        self._thread_id = ""
        self._gen_turn_reset()
        wq: queue.Queue = queue.Queue()
        self._writer_q = wq
        stderr_buf: list[bytes] = []
        threading.Thread(target=self._writer, args=(proc, wq), daemon=True).start()
        threading.Thread(target=lambda: stderr_buf.append(proc.stderr.read()), daemon=True).start()
        threading.Thread(target=self._reader, args=(gen, proc, stderr_buf), daemon=True).start()
        self._set_state(STARTING, "запускается")
        self._call("initialize", {"clientInfo": {"name": "recapybara", "title": "Recapybara", "version": "2.3"}})

    def _gen_turn_reset(self) -> None:
        self._turn = None
        self._turn_id = ""
        self._interrupting = False

    def _kill(self) -> None:
        self._gen += 1
        proc, self._proc = self._proc, None
        if self._writer_q:
            self._writer_q.put(None)
            self._writer_q = None
        if proc and proc.poll() is None:
            subprocess.run(["taskkill", "/F", "/T", "/PID", str(proc.pid)], capture_output=True,
                           stdin=subprocess.DEVNULL, creationflags=CREATE_NO_WINDOW)
        self._gen_turn_reset()
        self._initialized = False
        if self._workdir:
            shutil.rmtree(self._workdir, ignore_errors=True)
            self._workdir = None

    def _write(self, obj: dict) -> None:
        if self._writer_q:
            obj.setdefault("jsonrpc", "2.0")
            self._writer_q.put((json.dumps(obj, ensure_ascii=False) + "\n").encode("utf-8"))

    def _call(self, method: str, params) -> int:
        self._next_id += 1
        self._calls[self._next_id] = method
        self._write({"id": self._next_id, "method": method, "params": params})
        return self._next_id

    @staticmethod
    def _writer(proc: subprocess.Popen, wq: queue.Queue) -> None:
        while True:
            data = wq.get()
            if data is None:
                break
            try:
                proc.stdin.write(data)
                proc.stdin.flush()
            except OSError:
                break
        try:
            proc.stdin.close()
        except OSError:
            pass

    def _reader(self, gen: int, proc: subprocess.Popen, stderr_buf: list) -> None:
        for raw in proc.stdout:
            line = raw.decode("utf-8", "replace").strip()
            if not line.startswith("{"):
                continue
            try:
                self._msg.emit(gen, json.loads(line))
            except ValueError:
                continue
            except RuntimeError:  # the session object is already gone (app is closing)
                return
        proc.wait()
        time.sleep(0.1)
        try:
            self._closed.emit(gen, b"".join(stderr_buf).decode("utf-8", "replace"))
        except RuntimeError:
            pass

    # ---------- protocol ----------
    def _new_thread(self) -> None:
        self.dialog += 1
        self.asked = 0
        self._thread_id = ""
        self._set_state(STARTING, "начинает диалог")
        self._call("thread/start", {"model": self.model, "cwd": str(self._workdir), "sandbox": "read-only",
                                    "approvalPolicy": "never", "ephemeral": True,
                                    "baseInstructions": self.system_prompt or " ", "personality": "none"})

    def _start_turn(self, kind: str, blocks: list[dict]) -> None:
        self._turn = kind
        self._turn_id = ""
        self._interrupting = False
        self._text = ""
        self._item = ""
        self._last_usage = {}
        self._retry_note = ""
        self._started_at = time.monotonic()
        self._call("turn/start", {"threadId": self._thread_id, "effort": EFFORTS.get(self.effort, "low"),
                                  "input": convert_blocks(blocks, self._workdir or Path(tempfile.gettempdir()))})

    def _send_question(self, content: list[dict]) -> None:
        self._pending = None
        if self.prefix_provider:
            try:
                content = list(self.prefix_provider(self.asked == 0)) + list(content)
            except Exception:  # noqa: BLE001 - extra context must never block the question
                pass
        self.asked += 1
        self._start_turn("question", content)
        self._set_state(BUSY, "")

    def _interrupt(self) -> None:
        if self._interrupting:
            return
        self._interrupting = True
        if self._turn_id:
            self._call("turn/interrupt", {"threadId": self._thread_id, "turnId": self._turn_id})

    def _on_msg(self, gen: int, m: dict) -> None:
        if gen != self._gen:
            return
        if "method" in m and "id" in m:  # the server asks something (an approval): decline
            self._write({"id": m["id"], "error": {"code": -32601, "message": "not supported"}})
            return
        if "id" in m:
            self._on_response(m)
        elif "method" in m:
            self._on_note(m["method"], m.get("params") or {})

    def _on_response(self, m: dict) -> None:
        method = self._calls.pop(m.get("id"), "")
        err = m.get("error")
        res = m.get("result") or {}
        if method == "initialize":
            if err:
                self._set_state(ERROR, classify_error(str(err.get("message") or err)))
                return
            self._initialized = True
            self._write({"method": "initialized"})
            self._new_thread()
        elif method == "thread/start":
            if err:
                msg = classify_error(str(err.get("message") or err))
                self._set_state(ERROR, msg)
                if self._pending:
                    self._pending = None
                    self.failed.emit(msg)
                return
            self._thread_id = res["thread"]["id"]
            self.last_model = res.get("model") or self.model
            if self.warmup:
                self._start_turn("warmup", self.warmup)
                self._set_state(WARMING, "изучает материалы")
            else:
                self._set_state(READY, "")
                if self._pending:
                    self._send_question(self._pending)
        elif method == "turn/start":
            if self._turn is None:
                return  # a turn of a dialog that was already replaced
            if err:
                turn, self._turn = self._turn, None
                msg = classify_error(str(err.get("message") or err))
                if turn == "warmup":
                    self._set_state(ERROR, "не смог изучить материалы: " + msg)
                else:
                    self.failed.emit(msg)
                    self._set_state(READY, "")
                return
            tid = (res.get("turn") or {}).get("id") or ""
            if tid and not self._turn_id:
                self._turn_id = tid
                if self._interrupting:
                    self._call("turn/interrupt", {"threadId": self._thread_id, "turnId": tid})

    def _on_note(self, method: str, p: dict) -> None:
        if p.get("threadId") and self._thread_id and p["threadId"] != self._thread_id:
            return  # an old dialog's leftovers
        if method == "turn/started":
            tid = (p.get("turn") or {}).get("id") or ""
            if tid and not self._turn_id:
                self._turn_id = tid
                if self._interrupting:
                    self._call("turn/interrupt", {"threadId": self._thread_id, "turnId": tid})
        elif method == "item/agentMessage/delta":
            if self._turn != "question" or self._interrupting:
                return
            chunk = p.get("delta") or ""
            if p.get("itemId") != self._item:
                if self._text and not chunk.startswith(("\n", " ")):
                    chunk = "\n\n" + chunk
                self._item = p.get("itemId") or ""
            self._text += chunk
            self.delta.emit(chunk)
        elif method == "item/completed":
            item = p.get("item") or {}
            if item.get("type") == "agentMessage" and self._turn == "question" and item.get("id") != self._item \
                    and item.get("text") and not self._interrupting:
                chunk = ("\n\n" if self._text else "") + item["text"]  # a message that came without deltas
                self._item = item.get("id") or ""
                self._text += chunk
                self.delta.emit(chunk)
        elif method == "thread/tokenUsage/updated":
            self._last_usage = (p.get("tokenUsage") or {}).get("last") or {}
        elif method == "account/rateLimits/updated":
            info = limits_info(p.get("rateLimits"))
            if info:
                self.limits.emit(info)
        elif method == "model/rerouted":
            self.last_model = p.get("toModel") or p.get("model") or self.last_model
        elif method == "error":
            err = p.get("error") or {}
            if p.get("willRetry") and self._turn == "question":
                self._set_state(BUSY, "повтор запроса…")
            elif not p.get("willRetry"):
                self._retry_note = str(err.get("message") or "")
        elif method == "turn/completed":
            self._on_turn_done(p.get("turn") or {})

    def _on_turn_done(self, turn: dict) -> None:
        kind, self._turn = self._turn, None
        self._turn_id = ""
        interrupted = self._interrupting or turn.get("status") == "interrupted"
        self._interrupting = False
        u = self._last_usage
        ctx = int(u.get("totalTokens") or 0) or int(u.get("inputTokens") or 0) + int(u.get("outputTokens") or 0)
        if ctx:
            self.context_tokens.emit(ctx)
            cached = int(u.get("cachedInputTokens") or 0)
            self.usage.emit(kind or "question", {
                "input": max(0, int(u.get("inputTokens") or 0) - cached), "cache_write": 0, "cache_read": cached,
                "output": int(u.get("outputTokens") or 0), "cost": 0.0})
            limit = self.reset_at if self.reset_at else self.materials_tokens + CONTEXT_RESET_EXTRA
            if ctx - CODEX_OVERHEAD > limit:
                self._reset_after_turn = True
        failed = turn.get("status") == "failed"
        err = turn.get("error") or {}
        msg = ""
        if failed:
            msg = classify_error(str(err.get("message") or self._retry_note or "ответ не получен"),
                                 err.get("codexErrorInfo"))
        if kind == "warmup":
            if failed:
                self._set_state(ERROR, "не смог изучить материалы: " + msg)
                if self._pending:
                    self.failed.emit(msg)
                    self._pending = None
                return
            self._set_state(READY, "материалы изучены")
        elif kind == "question":
            if interrupted:
                pass
            elif failed:
                self.failed.emit(msg)
            elif self._text.strip():
                self.done.emit(self._text, time.monotonic() - self._started_at)
            else:
                self.failed.emit("ChatGPT вернул пустой ответ. Попробуйте ещё раз.")
            self._set_state(READY, "")
        if self._reset_after_turn and not self._pending:
            self._reset_after_turn = False
            self._new_thread()
            return
        if self._pending and self.state == READY:
            self._send_question(self._pending)

    def _on_closed(self, gen: int, stderr: str) -> None:
        if gen != self._gen:
            return
        if not self._initialized and not self._minimal and "error" in stderr.lower():
            # this Codex rejected one of our quiet flags: start once more without them
            self._minimal = True
            pending = self._pending
            self._proc = None
            self._spawn()
            self._pending = pending
            return
        turn, self._turn = self._turn, None
        self._proc = None
        tail = "\n".join(l for l in stderr.splitlines() if "ERROR" in l or "error" in l)[-300:]
        msg = classify_error(tail or "процесс Codex завершился")
        if turn == "question" or self._pending:
            self.failed.emit(msg)
        self._pending = None
        self._set_state(ERROR, msg)
