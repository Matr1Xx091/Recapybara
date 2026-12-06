"""A long-lived `claude -p --input-format stream-json` process.

The process is started once per session: course materials are sent in the first (warm-up) message,
so later questions reuse the cached prefix and skip CLI start-up. Questions are sent one at a time,
an answer can be interrupted with a control request, and the dialog is restarted when the context grows.
"""
import json
import queue
import shutil
import subprocess
import tempfile
import threading
import time
from pathlib import Path

from PySide6.QtCore import QObject, Signal

from recapybara.claude.cli import CREATE_NO_WINDOW, INSTALL_HELP, classify_error, find_claude

OFF, STARTING, WARMING, READY, BUSY, ERROR = "off", "starting", "warming", "ready", "busy", "error"
CONTEXT_RESET_EXTRA = 70_000


class ClaudeSession(QObject):
    state_changed = Signal(str, str)
    delta = Signal(str)
    done = Signal(str, float)
    failed = Signal(str)
    cancelled = Signal()
    context_tokens = Signal(int)
    usage = Signal(str, dict)  # turn kind (warmup | question), {input, cache_write, cache_read, output, cost}
    limits = Signal(dict)  # rate_limit_info of the subscription: unifiedWindows five_hour / seven_day

    # internal, emitted from reader threads
    _event = Signal(int, dict)
    _closed = Signal(int, str)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.model = "sonnet"
        self.last_model = ""  # the exact model id the server answered with (shown under the answer)
        self.effort = "low"
        self.system_prompt = ""
        self.warmup: list[dict] = []
        self.materials_tokens = 0
        self.state = OFF
        self.detail = ""
        self._gen = 0
        self._proc: subprocess.Popen | None = None
        self._writer_q: queue.Queue | None = None
        self._workdir: Path | None = None
        self._turn: str | None = None  # warmup | question | None
        self._pending: list[dict] | None = None
        self._interrupting = False
        self._text = ""
        self._new_block = False
        self._error_code = ""
        self._error_text = ""
        self._started_at = 0.0
        self._reset_after_turn = False
        self._cost_seen = 0.0
        # start a new dialog when one turn costs more context than this (None: materials + CONTEXT_RESET_EXTRA)
        self.reset_at: int | None = None
        self.dialog = 0  # increments with every new process: a new dialog without memory
        self.asked = 0  # questions sent in the current dialog
        # called right before a question is written: (fresh_dialog) -> blocks to put before the question
        self.prefix_provider = None
        self._event.connect(self._on_event)
        self._closed.connect(self._on_closed)

    # ---------- public ----------
    provider = "claude"

    def configure(self, model: str, effort: str, system_prompt: str, warmup: list[dict], materials_tokens: int,
                  api_key: str | None = None) -> None:  # api_key: same signature as GeminiSession, unused
        changed = (model, effort, system_prompt, warmup) != (self.model, self.effort, self.system_prompt, self.warmup)
        self.model, self.effort, self.system_prompt = model, effort, system_prompt
        self.warmup, self.materials_tokens = warmup, materials_tokens
        if changed and self.state != OFF:
            self.restart()

    def start(self) -> None:
        self._spawn()

    def restart(self) -> None:
        pending = self._pending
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
        else:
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
        self.state = state
        self.detail = detail
        self.state_changed.emit(state, detail)

    def _spawn(self) -> None:
        exe = find_claude()
        if not exe:
            self._set_state(ERROR, INSTALL_HELP)
            return
        self._gen += 1
        gen = self._gen
        self.dialog += 1
        self.asked = 0
        self._cost_seen = 0.0
        self._workdir = Path(tempfile.mkdtemp(prefix="recapybara_"))
        sys_file = self._workdir / "system_prompt.txt"
        sys_file.write_text(self.system_prompt, encoding="utf-8")
        args = [exe, "-p", "--input-format", "stream-json", "--output-format", "stream-json", "--verbose",
                "--include-partial-messages", "--model", self.model, "--effort", self.effort,
                "--system-prompt-file", str(sys_file), "--tools", "",
                "--safe-mode", "--strict-mcp-config", "--no-session-persistence", "--disable-slash-commands"]
        try:
            proc = subprocess.Popen(args, cwd=self._workdir, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                    stderr=subprocess.PIPE, creationflags=CREATE_NO_WINDOW)
        except OSError as e:
            self._set_state(ERROR, f"Не удалось запустить Claude Code: {e}")
            return
        self._proc = proc
        self._turn = None
        self._interrupting = False
        self._reset_after_turn = False
        wq: queue.Queue = queue.Queue()
        self._writer_q = wq
        stderr_buf: list[bytes] = []
        threading.Thread(target=self._writer, args=(proc, wq), daemon=True).start()
        threading.Thread(target=lambda: stderr_buf.append(proc.stderr.read()), daemon=True).start()
        threading.Thread(target=self._reader, args=(gen, proc, stderr_buf), daemon=True).start()
        if self.warmup:
            self._turn = "warmup"
            self._begin_turn()
            self._write({"type": "user", "message": {"role": "user", "content": self.warmup}})
            self._set_state(WARMING, "изучает материалы")
        else:
            self._set_state(READY, "")

    def _kill(self) -> None:
        self._gen += 1
        proc, self._proc = self._proc, None
        if self._writer_q:
            self._writer_q.put(None)
            self._writer_q = None
        if proc and proc.poll() is None:
            subprocess.run(["taskkill", "/F", "/T", "/PID", str(proc.pid)], capture_output=True,
                           stdin=subprocess.DEVNULL, creationflags=CREATE_NO_WINDOW)
        self._turn = None
        if self._workdir:
            shutil.rmtree(self._workdir, ignore_errors=True)
            self._workdir = None

    def _write(self, obj: dict) -> None:
        if self._writer_q:
            self._writer_q.put((json.dumps(obj, ensure_ascii=False) + "\n").encode("utf-8"))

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
                self._event.emit(gen, json.loads(line))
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

    # ---------- turns ----------
    def _begin_turn(self) -> None:
        self._text = ""
        self._new_block = False
        self._error_code = ""
        self._error_text = ""
        self._started_at = time.monotonic()

    def _send_question(self, content: list[dict]) -> None:
        self._pending = None
        self._turn = "question"
        self._interrupting = False
        self._begin_turn()
        if self.prefix_provider:
            try:
                content = list(self.prefix_provider(self.asked == 0)) + list(content)
            except Exception:  # noqa: BLE001 - extra context must never block the question
                pass
        self.asked += 1
        self._write({"type": "user", "message": {"role": "user", "content": content}})
        self._set_state(BUSY, "")

    def _interrupt(self) -> None:
        if not self._interrupting:
            self._interrupting = True
            self._write({"type": "control_request", "request_id": f"int{time.monotonic_ns()}",
                         "request": {"subtype": "interrupt"}})

    def _on_event(self, gen: int, ev: dict) -> None:
        if gen != self._gen:
            return
        kind = ev.get("type")
        if kind == "stream_event":
            e = ev.get("event", {})
            if e.get("type") == "message_start" and self._turn == "question" and ev.get("parent_tool_use_id") is None:
                self.last_model = (e.get("message") or {}).get("model") or self.last_model
            if e.get("type") == "content_block_delta" and e.get("delta", {}).get("type") == "text_delta":
                if ev.get("parent_tool_use_id") is None and self._turn == "question" and not self._interrupting:
                    chunk = e["delta"].get("text", "")
                    if self._text and self._new_block and not chunk.startswith(("\n", " ")):
                        chunk = "\n\n" + chunk
                    self._new_block = False
                    self._text += chunk
                    self.delta.emit(chunk)
            elif e.get("type") == "message_start" and self._text:
                self._new_block = True
        elif kind == "assistant" and ev.get("error"):
            self._error_code = str(ev["error"])
            content = ev.get("message", {}).get("content") or []
            self._error_text = " ".join(c.get("text", "") for c in content if isinstance(c, dict))
        elif kind == "rate_limit_event":
            if ev.get("rate_limit_info"):
                self.limits.emit(ev["rate_limit_info"])
            if ev.get("rate_limit_info", {}).get("status") == "rejected":
                self._error_code = self._error_code or "rate_limit"
        elif kind == "result":
            self._on_result(ev)

    def _on_result(self, ev: dict) -> None:
        turn, self._turn = self._turn, None
        usage = ev.get("usage") or {}
        ctx = sum(int(usage.get(k) or 0) for k in ("input_tokens", "cache_read_input_tokens",
                                                     "cache_creation_input_tokens", "output_tokens"))
        if ctx:
            self.context_tokens.emit(ctx)
            # total_cost_usd is cumulative for the process: report the part of this turn
            total = float(ev.get("total_cost_usd") or 0.0)
            cost, self._cost_seen = max(0.0, total - self._cost_seen), max(total, self._cost_seen)
            self.usage.emit(turn or "question", {
                "input": int(usage.get("input_tokens") or 0),
                "cache_write": int(usage.get("cache_creation_input_tokens") or 0),
                "cache_read": int(usage.get("cache_read_input_tokens") or 0),
                "output": int(usage.get("output_tokens") or 0),
                "cost": cost})
            limit = self.reset_at if self.reset_at else self.materials_tokens + CONTEXT_RESET_EXTRA
            if ctx > limit:
                self._reset_after_turn = True
        interrupted = self._interrupting
        self._interrupting = False
        is_error = bool(ev.get("is_error"))
        if turn == "warmup":
            if is_error or self._error_code:
                msg = classify_error(self._error_text or str(ev.get("result") or ""), self._error_code)
                self._set_state(ERROR, "не смог изучить материалы: " + msg)
                if self._pending:
                    self.failed.emit(msg)
                    self._pending = None
                return
            self._set_state(READY, "материалы изучены")
        elif turn == "question":
            if interrupted:
                pass
            elif is_error or self._error_code:
                self.failed.emit(classify_error(self._error_text or str(ev.get("result") or ""), self._error_code))
            else:
                text = self._text or str(ev.get("result") or "")
                if text.strip():
                    self.done.emit(text, time.monotonic() - self._started_at)
                else:
                    self.failed.emit("Claude вернул пустой ответ. Попробуйте ещё раз.")
            self._set_state(READY, "")
        if self._reset_after_turn and not self._pending:
            self.restart()
            self._set_state(self.state, "начат новый диалог: контекст разросся")
            return
        if self._pending and self.state == READY:
            self._send_question(self._pending)

    def _on_closed(self, gen: int, stderr: str) -> None:
        if gen != self._gen:
            return
        turn, self._turn = self._turn, None
        self._proc = None
        msg = classify_error(self._error_text or stderr or "процесс Claude Code завершился", self._error_code)
        if turn == "question" or self._pending:
            self.failed.emit(msg)
        self._pending = None
        self._set_state(ERROR, msg)
