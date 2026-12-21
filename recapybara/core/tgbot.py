"""The user's own Telegram bot: long polling for commands, a queue for sending. Plain urllib (no extra packages).

Only one chat may control the program: the one linked with «/start <code>» (the code lives only in this run of the
program and goes into the t.me link opened from the settings). Every other chat gets a polite refusal."""
import json
import queue
import secrets
import threading
import time
import urllib.error
import urllib.request
import uuid

from PySide6.QtCore import QObject, Signal, Slot

API = "https://api.telegram.org/bot{token}/{method}"
POLL_TIMEOUT = 25


class TgError(Exception):
    def __init__(self, code: int, text: str):
        super().__init__(text)
        self.code = code


def call(token: str, method: str, params: dict | None = None, files: dict | None = None, timeout: float = 20):
    """One Bot API request. files: {field: (filename, bytes)} -> multipart. Raises TgError."""
    url = API.format(token=token, method=method)
    if files:
        boundary = uuid.uuid4().hex
        parts = []
        for k, v in (params or {}).items():
            if v is None:
                continue
            v = json.dumps(v, ensure_ascii=False) if isinstance(v, (dict, list)) else str(v)
            parts.append(f'--{boundary}\r\nContent-Disposition: form-data; name="{k}"\r\n\r\n{v}\r\n'.encode())
        for k, (name, data) in files.items():
            ctype = {"jpg": "image/jpeg", "txt": "text/plain; charset=utf-8"}.get(name.rsplit(".", 1)[-1], "image/png")
            parts.append(f'--{boundary}\r\nContent-Disposition: form-data; name="{k}"; filename="{name}"\r\n'
                         f'Content-Type: {ctype}\r\n\r\n'.encode() + data + b"\r\n")
        parts.append(f"--{boundary}--\r\n".encode())
        body, ctype = b"".join(parts), f"multipart/form-data; boundary={boundary}"
    else:
        body = json.dumps({k: v for k, v in (params or {}).items() if v is not None}, ensure_ascii=False).encode()
        ctype = "application/json"
    req = urllib.request.Request(url, data=body, headers={"Content-Type": ctype}, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            data = json.loads(r.read().decode())
    except urllib.error.HTTPError as e:
        try:
            data = json.loads(e.read().decode())
        except ValueError:
            raise TgError(e.code, f"HTTP {e.code}") from None
    except (urllib.error.URLError, TimeoutError, OSError) as e:
        raise TgError(0, f"нет связи с Telegram ({getattr(e, 'reason', e)})") from None
    if not data.get("ok"):
        raise TgError(int(data.get("error_code") or 0), str(data.get("description") or "ошибка Telegram"))
    return data.get("result")


def explain(e: TgError) -> str:
    if e.code == 401 or e.code == 404:
        return "Неверный токен бота"
    if e.code == 409:
        return "Этим ботом уже пользуется другая программа. Создайте для Recapybara отдельного бота"
    return str(e)


class TgBot(QObject):
    """state(kind, text): off | connecting | ok | error.  update(dict): a message or button press from the linked
    chat (or a /start with the right code from a new one): handled on the GUI thread."""

    state = Signal(str, str)
    update = Signal(dict)
    _done = Signal(object, object)  # callback, result: sender thread -> GUI thread

    def __init__(self, parent=None):
        super().__init__(parent)
        self.token = ""
        self.username = ""
        self.chat_id = 0
        self.pair_code = ""
        self.new_code()
        self._gen = 0
        self._q: queue.Queue = queue.Queue()
        self._done.connect(self._run)
        threading.Thread(target=self._sender, daemon=True).start()

    def new_code(self) -> str:
        """A 6-digit pairing code: typed into the bot or sent by the «Открыть бота» link. Lives only in this run."""
        self.pair_code = f"{secrets.randbelow(1_000_000):06d}"
        return self.pair_code

    @Slot(object, object)
    def _run(self, cb, res) -> None:
        try:
            cb(res)
        except Exception as e:  # noqa: BLE001 - a broken callback must not kill the bot
            from recapybara.core.errlog import log_error
            log_error(f"Telegram: {type(e).__name__}: {e}")

    @property
    def running(self) -> bool:
        return bool(self.token)

    def link_url(self) -> str:
        return f"https://t.me/{self.username}?start={self.pair_code}" if self.username else ""

    # ---------- polling ----------
    def start(self, token: str, chat_id: int) -> None:
        self.stop()
        self.token, self.chat_id = token.strip(), int(chat_id or 0)
        if not self.token:
            return
        self._gen += 1
        self.state.emit("connecting", "Подключаюсь к Telegram…")
        threading.Thread(target=self._poll, args=(self._gen, self.token), daemon=True).start()

    def stop(self) -> None:
        self._gen += 1
        if self.token:
            self.token = ""
            self.username = ""
            self.state.emit("off", "")

    def _poll(self, gen: int, token: str) -> None:
        offset, fails = 0, 0
        while gen == self._gen:
            try:
                if not self.username:
                    me = call(token, "getMe", timeout=15)
                    if gen != self._gen:
                        return
                    self.username = me.get("username", "")
                    call(token, "setMyCommands", {"commands": [
                        {"command": "menu", "description": "Кнопки управления"},
                        {"command": "ask", "description": "Задать свой вопрос"},
                        {"command": "status", "description": "Что сейчас происходит"},
                        {"command": "control", "description": "Ассистент, модель, распознавание"},
                        {"command": "shots", "description": "Скрины в контексте"},
                        {"command": "clear", "description": "Забыть ответы, транскрипт или скрины"},
                        {"command": "transcript", "description": "Последние фразы лекции"}]}, timeout=15)
                    # the program may have been closed for a while: old button presses must not fire now
                    old = call(token, "getUpdates", {"offset": -1, "timeout": 0}, timeout=15) or []
                    offset = old[-1]["update_id"] + 1 if old else 0
                    self.state.emit("ok", f"@{self.username}")
                ups = call(token, "getUpdates", {"offset": offset, "timeout": POLL_TIMEOUT,
                                                 "allowed_updates": ["message", "callback_query"]},
                           timeout=POLL_TIMEOUT + 10) or []
                if gen != self._gen:
                    return
                if fails:
                    fails = 0
                    self.state.emit("ok", f"@{self.username}")
                for u in ups:
                    offset = u["update_id"] + 1
                    self.update.emit(u)
            except TgError as e:
                if gen != self._gen:
                    return
                fails += 1
                if e.code in (401, 404):
                    self.state.emit("error", explain(e))
                    return
                self.state.emit("error", explain(e))
                time.sleep(min(60, 3 * fails))

    # ---------- sending (one queue: messages arrive in order) ----------
    def _sender(self) -> None:
        while True:
            token, method, params, files, cb = self._q.get()
            res = None
            for attempt in range(3):
                try:
                    res = call(token, method, params, files, timeout=60 if files else 20)
                    break
                except TgError as e:
                    if e.code == 429:  # flood control: wait as asked
                        time.sleep(3 + 2 * attempt)
                        continue
                    if e.code == 400 and "not modified" in str(e):
                        break
                    if e.code == 0 and attempt < 2:
                        time.sleep(2)
                        continue
                    from recapybara.core.errlog import log_error
                    log_error(f"Telegram {method}: {e}")
                    break
            if cb:
                self._done.emit(cb, res)

    def api(self, method: str, params: dict, files: dict | None = None, cb=None) -> None:
        if self.token:
            self._q.put((self.token, method, params, files, cb))

    def send(self, html: str, kb: dict | None = None, cb=None, chat_id: int = 0) -> None:
        self.api("sendMessage", {"chat_id": chat_id or self.chat_id, "text": html, "parse_mode": "HTML",
                                 "link_preview_options": {"is_disabled": True}, "reply_markup": kb}, cb=cb)

    def edit(self, mid: int, html: str, kb: dict | None = None) -> None:
        self.api("editMessageText", {"chat_id": self.chat_id, "message_id": mid, "text": html, "parse_mode": "HTML",
                                     "link_preview_options": {"is_disabled": True}, "reply_markup": kb})

    def delete(self, mid: int) -> None:
        self.api("deleteMessage", {"chat_id": self.chat_id, "message_id": mid})

    def action(self, what: str = "typing") -> None:
        self.api("sendChatAction", {"chat_id": self.chat_id, "action": what})

    def answer_button(self, qid: str, text: str = "") -> None:
        self.api("answerCallbackQuery", {"callback_query_id": qid, "text": text or None})

    def photos(self, pngs: list[bytes], caption: str, kb: dict | None = None, cb=None) -> None:
        """One picture as a photo (with buttons); several as albums of up to 10, the caption on the first."""
        if len(pngs) == 1:
            self.api("sendPhoto", {"chat_id": self.chat_id, "caption": caption, "parse_mode": "HTML",
                                   "reply_markup": kb}, {"photo": ("answer.png", pngs[0])}, cb=cb)
            return
        for start in range(0, len(pngs), 10):
            part = pngs[start:start + 10]
            if len(part) == 1:
                self.api("sendPhoto", {"chat_id": self.chat_id}, {"photo": ("answer.png", part[0])})
                continue
            media = [{"type": "photo", "media": f"attach://p{i}"} for i in range(len(part))]
            if start == 0:
                media[0].update(caption=caption, parse_mode="HTML")
            self.api("sendMediaGroup", {"chat_id": self.chat_id, "media": media},
                     {f"p{i}": (f"answer{start + i + 1}.png", data) for i, data in enumerate(part)})
        if kb:  # an album cannot carry buttons
            self.send("⬆️ Ответ картинками", kb)
        if cb:
            self.api("getMe", {}, cb=cb)  # runs after the album: the callback fires once it is sent

    def document(self, data: bytes, name: str, caption: str = "") -> None:
        self.api("sendDocument", {"chat_id": self.chat_id, "caption": caption or None, "parse_mode": "HTML"},
                 {"document": (name, data)})

    def pictures(self, items: list[tuple[bytes, str]]) -> None:
        """JPEG screenshots, each with its own caption: one photo, or albums of up to 10."""
        for start in range(0, len(items), 10):
            part = items[start:start + 10]
            if len(part) == 1:
                self.api("sendPhoto", {"chat_id": self.chat_id, "caption": part[0][1], "parse_mode": "HTML"},
                         {"photo": ("shot.jpg", part[0][0])})
                continue
            media = [{"type": "photo", "media": f"attach://s{i}", "caption": cap, "parse_mode": "HTML"}
                     for i, (_d, cap) in enumerate(part)]
            self.api("sendMediaGroup", {"chat_id": self.chat_id, "media": media},
                     {f"s{i}": (f"shot{start + i + 1}.jpg", d) for i, (d, _c) in enumerate(part)})
