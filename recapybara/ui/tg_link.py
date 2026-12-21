"""The bridge between the window and the user's Telegram bot: buttons and questions from the phone drive the session,
answers go to the phone (text, or pictures when there are formulas)."""
from datetime import datetime

from PySide6.QtCore import QObject

from recapybara.core.tgbot import TgBot
from recapybara.core.tgformat import esc, needs_picture, split_md, to_html
from recapybara.ui import exporter

ICONS = {"По речи": "🎙", "По экрану": "🖥", "Речь + экран": "🎙🖥", "Вопрос": "❓", "Автоответ": "⚡"}
B_SPEECH, B_SCREEN, B_BOTH = "🎙 По речи", "🖥 По экрану", "🎙🖥 Речь + экран"
B_TRANSCRIPT, B_SHOTS, B_PAUSE, B_RESUME = "📝 Транскрипт", "📸 Скрины", "⏸ Пауза", "▶️ Продолжить"
B_STATUS, B_START, B_END = "ℹ️ Статус", "▶️ Начать запись", "⏹ Закончить запись"
B_CONTROL, B_CLEAR, B_ASK = "⚙️ Управление", "🧹 Очистить", "✍️ Свой вопрос"
ASK_MINUTES = [1, 2, 3, 5, 10, 15, 20, 30, 45, 60, 0]  # the same choices as the «мин» box in the window
SHOW_MINUTES = [1, 3, 5, 10, 15, 30, 60, 0]
MAX_CODE_TRIES = 5  # wrong pairing codes from one chat before it is ignored until the program restarts
STT_NAMES = {"gemini": "Gemini Live", "groq": "Groq", "local": "Whisper на ПК"}
AI_TITLES = {"claude": "Claude", "gemini": "Gemini", "chatgpt": "ChatGPT"}
SHOT_STATES = {"pending": ("✅", "уйдёт со следующим вопросом"), "seen": ("👁", "ассистент уже видел"),
               "off": ("⏸", "не выбран, не уйдёт")}
TRANSCRIPT_CHARS = 3500
KEEP_ENTRIES = 60  # answers whose «Текстом» button still works


def _ago(minutes: float) -> str:
    m = int(minutes)
    return f"{m // 60} ч {m % 60} мин" if m >= 60 else f"{m} мин"


class TgLink(QObject):
    def __init__(self, win):
        super().__init__(win)
        self.win = win
        self.s = win.settings
        self.bot = TgBot(self)
        self.bot.state.connect(self._on_state)
        self.bot.update.connect(self._on_update)
        self.renderer = None
        self.kind, self.text = "off", ""
        self._entries: dict[str, dict] = {}
        self._refused: set[int] = set()
        self._tries: dict[int, int] = {}
        self._n = 0
        self._shots_mid = 0  # the «Скрины» panel in the chat: refreshed when the screenshots change
        self._shots_shown = ""

    # ---------- connection ----------
    @property
    def linked(self) -> bool:
        """A short network outage does not lose answers: the sender retries."""
        return bool(self.bot.running and self.s.tg_chat_id)

    def restart(self) -> None:
        if self.s.tg_token:
            self.bot.start(self.s.tg_token, self.s.tg_chat_id)
        else:
            self.bot.stop()
        self._show_state()

    def connect_token(self, token: str) -> None:
        token = token.strip()
        if token != self.s.tg_token:  # another bot: the phone links again
            self.s.tg_chat_id, self.s.tg_chat_name = 0, ""
        self.s.tg_token = token
        self.s.save()
        self.restart()

    def unlink(self) -> None:
        if self.linked:
            self.bot.send("🔌 Бот отвязан от Recapybara. Чтобы привязать снова, нажмите «Открыть бота» в настройках "
                          "программы.", {"remove_keyboard": True})
        self.s.tg_chat_id, self.s.tg_chat_name = 0, ""
        self.s.save()
        self.bot.chat_id = 0
        self._show_state()

    def forget_bot(self) -> None:
        self.unlink()
        self.s.tg_token = ""
        self.s.save()
        self.restart()

    def _on_state(self, kind: str, text: str) -> None:
        self.kind, self.text = kind, text
        self._show_state()

    def _show_state(self) -> None:
        card = self.win.settings_page.tg_card
        card.set_state(self.kind if self.s.tg_token else "off", self.text, self.bot.username, self.s.tg_chat_name,
                       self.bot.pair_code)
        self.win.page.tg_btn.setVisible(bool(self.s.tg_token and self.s.tg_chat_id))

    def open_bot(self) -> None:
        from PySide6.QtCore import QUrl
        from PySide6.QtGui import QDesktopServices
        if not self.bot.username:
            return
        url = f"https://t.me/{self.bot.username}" if self.s.tg_chat_id else self.bot.link_url()
        QDesktopServices.openUrl(QUrl(url))

    # ---------- keyboard and service messages ----------
    def keyboard(self) -> dict:
        w = self.win
        if not w.session:
            rows = [[B_START], [B_CONTROL, B_STATUS]]
        else:
            rows = [[B_SPEECH, B_SCREEN, B_BOTH],
                    [B_ASK, B_TRANSCRIPT, B_SHOTS],
                    [B_RESUME if w.session.paused else B_PAUSE, B_CLEAR, B_CONTROL],
                    [B_STATUS, B_END]]
        return {"keyboard": [[{"text": t} for t in r] for r in rows], "resize_keyboard": True, "is_persistent": True,
                "input_field_placeholder": "Вопрос ассистенту…" if w.session else "Запись не идёт"}

    def note(self, html: str) -> None:
        """A short service message that also refreshes the buttons under the input field."""
        if self.linked:
            self.bot.send(html, self.keyboard())

    def session_changed(self, what: str) -> None:
        w = self.win
        if not self.linked:
            return
        if what == "start":
            self.note(f"▶️ <b>Запись началась</b> · {datetime.now():%H:%M}\n"
                      f"Ассистент: {esc(self._assistant())}. Спрашивайте кнопками или пишите вопрос текстом.")
        elif what == "end":
            self.note("⏹ <b>Запись закончена</b>")
        elif what == "pause" and w.session:
            self.note("⏸ <b>Запись на паузе</b>" if w.session.paused else "▶️ <b>Запись продолжается</b>")

    def _assistant(self) -> str:
        w = self.win
        return f"{w._ai()} · {w._model_label(self.s.llm_provider, w._ai_model())}"

    # ---------- incoming ----------
    def _on_update(self, u: dict) -> None:
        if "callback_query" in u:
            self._on_button(u["callback_query"])
            return
        m = u.get("message") or {}
        chat = m.get("chat") or {}
        if chat.get("type") != "private":
            return
        cid, text = int(chat.get("id") or 0), (m.get("text") or "").strip()
        if not self.s.tg_chat_id:
            self._pairing(cid, text, m.get("from") or {})
            return
        if cid != self.s.tg_chat_id:
            if cid not in self._refused:
                self._refused.add(cid)
                self.bot.send("Это личный бот Recapybara, он уже привязан к другому аккаунту.", chat_id=cid)
            return
        if not text:
            if m.get("photo") or m.get("document") or m.get("voice"):
                self.bot.send("Пока я понимаю только текст и кнопки снизу.", self.keyboard())
            return
        self._command(text)

    def _pairing(self, cid: int, text: str, who: dict) -> None:
        """Not linked yet: «/start <code>» from the link, or the 6-digit code typed by hand (spaces allowed)."""
        tries = self._tries.get(cid, 0)
        if tries >= MAX_CODE_TRIES:
            return
        bare = text[6:].strip() if text.startswith("/start") else text
        digits = "".join(ch for ch in bare if not ch.isspace() and ch != "-")
        if digits and digits == self.bot.pair_code:
            self._tries.pop(cid, None)
            self._link(cid, who)
            return
        if digits.isdigit() and len(digits) >= 4:
            self._tries[cid] = tries + 1
            left = MAX_CODE_TRIES - tries - 1
            self.bot.send("❌ Код не подошёл." + (f" Осталось попыток: {left}. Код — в программе: Настройки → "
                                                 "Telegram." if left else " Попытки закончились."), chat_id=cid)
            return
        self.bot.send("👋 Это бот Recapybara.\n\nЧтобы привязать его, отправьте сюда <b>код сопряжения</b> из "
                      "программы (Настройки → Telegram) — или нажмите там «Открыть бота».", chat_id=cid)

    def new_code(self) -> None:
        self.bot.new_code()
        self._tries.clear()
        self._show_state()

    def _link(self, cid: int, who: dict) -> None:
        name = " ".join(x for x in (who.get("first_name"), who.get("last_name")) if x) or "вы"
        if who.get("username"):
            name += f" (@{who['username']})"
        self.s.tg_chat_id, self.s.tg_chat_name = cid, name
        self.s.save()
        self.bot.chat_id = cid
        self.bot.new_code()  # a used code never links a second account
        self._show_state()
        self.win.banner.show_message(f"Telegram привязан: {name}", "ok", 5000)
        self.note("✅ <b>Recapybara на связи!</b>\n\n"
                  "Пока программа открыта на компьютере, отсюда можно:\n"
                  "• 🎙 / 🖥 — получить ответ по речи или по экрану;\n"
                  "• ✍️ написать свой вопрос — ассистент ответит с учётом транскрипта;\n"
                  "• 📸 сделать и посмотреть скрины, 📝 последние фразы, ⏸ пауза;\n"
                  "• ⚙️ выбрать ассистента, модель и распознавание речи;\n"
                  "• 🧹 забыть прошлые ответы, транскрипт или скрины.\n\n"
                  "Ответы приходят сюда же; с формулами — красивыми картинками.")

    def _command(self, text: str) -> None:
        w = self.win
        cmd = text.split("@")[0] if text.startswith("/") else text
        if cmd.startswith("/start") or cmd == "/menu":
            self.note("Кнопки снизу 👇" if w.session else "Запись не идёт. Нажмите «▶️ Начать запись».")
            return
        if cmd in (B_STATUS, "/status"):
            self.bot.send(self._status(), self.keyboard())
            return
        if cmd in (B_CONTROL, "/control"):
            self.bot.send(*self._panel("main"))
            return
        if cmd == B_START:
            if w.session:
                self.note("Запись уже идёт.")
            else:
                w.start_session(confirmed=True)
            return
        if not w.session:
            self.note("Запись не идёт. Нажмите «▶️ Начать запись» — или начните её на компьютере.")
            return
        if cmd in (B_SPEECH, B_SCREEN, B_BOTH):
            self.ask({B_SPEECH: "speech", B_SCREEN: "screen", B_BOTH: "both"}[cmd])
        elif cmd in (B_ASK, "/ask"):
            m = self.s.minutes
            span = "весь транскрипт" if not m else f"транскрипт за последние {m} мин"
            self.bot.send(f"✍️ <b>Ваш вопрос</b>\nНапишите его следующим сообщением — ассистент ответит, учитывая "
                          f"{span} и выбранные скрины.\n\n<i>Сколько транскрипта брать — в ⚙️ Управление → Транскрипт. "
                          "Вопрос можно писать и без этой кнопки.</i>",
                          {"force_reply": True, "input_field_placeholder": "Ваш вопрос ассистенту…"})
        elif cmd in (B_TRANSCRIPT, "/transcript"):
            self.bot.send(*self._transcript())
        elif cmd in (B_SHOTS, "/shots"):
            html, kb = self._shots_panel()
            self.bot.send(html, kb, cb=self._remember_shots_panel)
        elif cmd in (B_CLEAR, "/clear"):
            self.bot.send(*self._panel("clear"))
        elif cmd in (B_PAUSE, B_RESUME):
            if (cmd == B_PAUSE) != w.session.paused:
                w.toggle_pause()  # sends the new state itself
            else:
                self.note("⏸ Запись уже на паузе" if w.session.paused else "▶️ Запись уже идёт")
        elif cmd == B_END:
            self.bot.send("Закончить запись на компьютере?", {"inline_keyboard": [[
                {"text": "Да, закончить", "callback_data": "end:yes"}, {"text": "Нет", "callback_data": "end:no"}]]})
        elif cmd.startswith("/"):
            self.note("Не знаю такой команды. Кнопки снизу 👇")
        else:
            self.ask("note", cmd)

    def _on_button(self, q: dict) -> None:
        cid = int(((q.get("message") or {}).get("chat") or {}).get("id") or 0)
        data = q.get("data") or ""
        if not self.s.tg_chat_id or cid != self.s.tg_chat_id:
            self.bot.answer_button(q.get("id", ""))
            return
        mid = (q.get("message") or {}).get("message_id")
        if data.startswith(("p:", "ai:", "stt:", "set:", "clr:", "sh:", "ctx:", "tr:")):
            self._on_panel_button(q, data, mid)
            return
        if data == "stop":
            self.bot.answer_button(q["id"], "Останавливаю")
            self.win.stop_answer()
        elif data.startswith("text:"):
            e = self._entries.get(data[5:])
            self.bot.answer_button(q["id"], "" if e else "Этот ответ уже не найти")
            if e:
                for part in split_md(e.get("md") or ""):
                    self.bot.api("sendMessage", {"chat_id": self.s.tg_chat_id, "text": part})
        elif data in ("end:yes", "end:no"):
            self.bot.answer_button(q["id"])
            if mid:
                self.bot.delete(mid)
            if data == "end:yes" and self.win.session:
                self.win.end_session()
        else:
            self.bot.answer_button(q["id"])

    # ---------- questions from the phone ----------
    def ask(self, mode: str, text: str = "") -> None:
        w = self.win
        before = len(w.history)
        if w._active_entry is not None:
            self.bot.send("⏳ Ассистент ещё отвечает на прошлый вопрос. Подождите или остановите его.",
                          {"inline_keyboard": [[{"text": "⏹ Остановить", "callback_data": "stop"}]]})
            return
        if self.s.tg_fresh and any(not e.get("forgot") for e in w.history):
            w._forget(False, True, False)  # the assistant forgets the previous answers; they stay on the screen
        w.ask(mode, tg_note=text)
        if len(w.history) == before:  # nothing was asked: no transcript yet
            minutes = w.page.minutes.value()
            span = f"За последние {minutes} мин" if minutes else "Пока"
            self.note(f"🤷 {span} в транскрипте ничего нет. Напишите вопрос текстом или спросите по экрану.")
            return
        e = w.history[-1]
        e["origin"] = "tg"
        what = {"speech": "по речи", "screen": "по экрану", "both": "по речи и экрану", "note": ""}[mode]
        self.bot.send(f"⏳ {esc(w._ai())} думает{' · ' + what if what else ''}…",
                      {"inline_keyboard": [[{"text": "⏹ Остановить", "callback_data": "stop"}]]},
                      cb=lambda r: self._waiting(e, r))
        self.bot.action("typing")

    def _waiting(self, e: dict, msg) -> None:
        if not msg:
            return
        if e.get("status") in ("thinking", "streaming"):
            e["tg_wait"] = msg["message_id"]
        else:  # the answer was faster than the «thinking» message
            self.bot.delete(msg["message_id"])

    # ---------- answers to the phone ----------
    def finished(self, e: dict) -> None:
        """Called by the window for every finished answer."""
        wait = e.pop("tg_wait", None)
        if not self.linked:
            return
        if wait:
            self.bot.delete(wait)
        from_phone = e.get("origin") == "tg"
        if not (from_phone or self.s.tg_auto_send):
            return
        if e["status"] == "cancelled":
            if from_phone:
                self.bot.send("⏹ Ответ остановлен.")
            return
        self.deliver(e)

    def send_entry(self, e: dict | None) -> None:
        """The ✈ button over the answer."""
        w = self.win
        if not (self.s.tg_token and self.s.tg_chat_id):
            w.banner.show_message("Сначала подключите бота: Настройки → Telegram.", "info", 4000)
            return
        if self.kind != "ok":
            w.banner.show_message(f"Telegram сейчас недоступен: {self.text or 'нет связи'}", "warn", 5000)
            return
        if not e or e["status"] in ("thinking", "streaming") or not (e.get("md") or e.get("error")):
            w.banner.show_message("Этот ответ ещё не готов.", "info", 2500, log=False)
            return
        self.deliver(e)
        w.banner.show_message("Ответ отправлен в Telegram", "ok", 2500, log=False)

    def _header(self, e: dict) -> str:
        icon = ICONS.get(e["title"], "💬")
        kind = exporter.KIND_NAMES.get(e["title"], e["title"])
        bits = [f"{icon} <b>{esc(kind)}</b>", e["time"]]
        if e.get("model"):
            bits.append(esc(e["model"]))
        if e.get("seconds"):
            bits.append(f"{e['seconds']:.1f} с".replace(".", ","))
        head = " · ".join(bits)
        note = (e.get("note") or "").strip()
        if note:
            head += f"\n<blockquote>{esc(note if len(note) <= 600 else note[:600] + '…')}</blockquote>"
        return head

    def deliver(self, e: dict) -> None:
        md, head = e.get("md") or "", self._header(e)
        e["tg_sent"] = True
        if e.get("error") and not md:
            self.bot.send(f"{head}\n\n⚠️ {esc(e['error'])}")
            return
        if needs_picture(md):
            self._n += 1
            key = str(self._n)
            self._entries[key] = e
            while len(self._entries) > KEEP_ENTRIES:
                self._entries.pop(next(iter(self._entries)))
            kb = {"inline_keyboard": [[{"text": "📄 Текстом (LaTeX)", "callback_data": f"text:{key}"}]]}
            if self.renderer is None:
                from recapybara.ui.tg_render import AnswerRenderer
                self.renderer = AnswerRenderer(self)
            self.bot.action("upload_photo")
            data = exporter.document([(1, e)], "", False, False)
            data["title"] = exporter.KIND_NAMES.get(e["title"], e["title"])
            data["subtitle"] = " · ".join(x for x in (e["time"], e.get("model", ""),
                                                      f"ответ за {e['seconds']:.1f} с".replace(".", ",")
                                                      if e.get("seconds") else "") if x)
            caption = head if len(head) <= 1000 else head[:990] + "…"

            def ready(pngs):
                if pngs:
                    self.bot.photos(pngs, caption, kb)
                else:  # the picture failed: at least the text
                    self._send_text(head, md, e)
            self.renderer.render(data, ready)
        else:
            self._send_text(head, md, e)

    def _send_text(self, head: str, md: str, e: dict) -> None:
        parts = split_md(md)
        for i, part in enumerate(parts):
            body = to_html(part)
            html = f"{head}\n\n{body}" if i == 0 else body
            if i == len(parts) - 1 and e.get("error"):
                html += f"\n\n⚠️ {esc(e['error'])}"
            plain = part

            def fallback(res, plain=plain, first=i == 0):
                if res is None:  # Telegram did not accept the markup: the same text without it
                    self.bot.api("sendMessage", {"chat_id": self.s.tg_chat_id, "text": plain})
            self.bot.send(html, cb=fallback)

    # ---------- status and transcript ----------
    def _status(self) -> str:
        w = self.win
        from recapybara.ui.main_window import CLAUDE_STATES
        from recapybara.ui.stt_view import chip_text
        lines = ["<b>Recapybara</b>"]
        if not w.session:
            lines.append("⚪️ Запись не идёт")
        else:
            took = (datetime.now() - w.session.started).total_seconds() / 60
            lines.append(("⏸ На паузе" if w.session.paused else "🔴 Запись идёт") + f" · {_ago(took)}")
            label = CLAUDE_STATES.get(w.claude.state, ("", ""))[0].format(ai=w._ai())
            lines.append(f"🤖 {esc(self._assistant())}" + (f" — {esc(label.split(' ', 1)[-1])}" if label else ""))
            if w.whisper_chip.full:
                lines.append(f"🎧 Распознавание: {esc(chip_text(w.whisper_chip.full))}")
            known, _all = w.session.transcript_counts()
            done = sum(1 for e in w.history if e["status"] == "done")
            lines.append(f"📝 Фраз: {known} · ответов: {done}")
        return "\n".join(lines)

    @staticmethod
    def _span(m: int) -> str:
        return "всё" if not m else f"{m} мин" if m < 60 else f"{m // 60} ч"

    def _transcript(self, minutes: int | None = None) -> tuple[str, dict]:
        """The last minutes of the transcript, with buttons to show more or less, refresh, or get it all as a file."""
        w, b = self.win, self._btn
        minutes = self.s.tg_show_minutes if minutes is None else minutes
        rows_all = w.session.transcript_rows(False) if w.session else []
        rows = rows_all
        if minutes and rows:
            now = datetime.now()
            cutoff = now.timestamp() - minutes * 60
            rows = [r for r in rows if datetime.combine(now.date(), datetime.strptime(r["t"], "%H:%M:%S").time())
                    .timestamp() >= cutoff]
        out, size = [], 0
        for r in reversed(rows):
            who = "Они" if r["src"] == "them" else "Я"
            line = f"<code>{r['t'][:5]}</code> <b>{who}:</b> {esc(r['text'])}"
            if size + len(line) > TRANSCRIPT_CHARS:
                break
            out.append(line)
            size += len(line) + 1
        out.reverse()
        title = "Весь транскрипт" if not minutes else f"Транскрипт за {self._span(minutes)}"
        head = f"📝 <b>{title}</b>"
        if not rows_all:
            body = "Пока пусто: никто ничего не сказал."
        elif not rows:
            body = f"За {self._span(minutes)} ничего не сказано. Выберите больше времени 👇"
        else:
            body = "\n".join(out)
            if len(out) < len(rows):
                head += f" · последние {len(out)} из {len(rows)} фраз"
        a = self.s.minutes
        kb = [[b(("✓ " if m == minutes else "") + self._span(m), f"tr:{m}") for m in SHOW_MINUTES[:4]],
              [b(("✓ " if m == minutes else "") + self._span(m), f"tr:{m}") for m in SHOW_MINUTES[4:]],
              [b("🔄 Обновить", f"tr:{minutes}"), b("📄 Файлом", "tr:file")],
              [b(f"🤖 Ассистенту: {self._span(a)} ▸", "p:ctx")]]
        return f"{head}\n\n{body}", {"inline_keyboard": kb}

    def _transcript_file(self) -> None:
        w = self.win
        rows = w.session.transcript_rows(False) if w.session else []
        if not rows:
            self.bot.send("📝 Транскрипт пока пуст.")
            return
        text = "\n".join(f"[{r['t']}] {'Они' if r['src'] == 'them' else 'Я'}: {r['text']}" for r in rows)
        started = w.session.started
        self.bot.document(text.encode("utf-8"), f"Транскрипт {started:%Y-%m-%d %H-%M}.txt",
                          f"📄 Весь транскрипт · {len(rows)} фраз · с {started:%H:%M}")

    # ---------- panels: «Управление», «Очистить», «Скрины» (one message, edited in place) ----------
    @staticmethod
    def _btn(text: str, data: str) -> dict:
        return {"text": text, "callback_data": data}

    def _panel(self, name: str, done: str = "") -> tuple[str, dict]:
        w, s, b = self.win, self.s, self._btn
        back = [b("← Назад", "p:main")]
        tick = lambda on: "✓ " if on else ""  # noqa: E731
        if name == "ai":
            p = s.llm_provider
            rows = [[b(tick(k == p) + t, f"ai:p:{k}") for k, t in AI_TITLES.items()]]
            models = self._models(p)
            cur = w._ai_model()
            row = []
            for i, (mid, title) in enumerate(models):
                row.append(b(tick(mid == cur) + title, f"ai:m:{i}"))
                if len(row) == 2:
                    rows.append(row)
                    row = []
            if row:
                rows.append(row)
            if p == "claude":
                from recapybara.core.settings import EFFORTS
                rows.append([b(tick(k == s.claude_effort) + t, f"ai:e:{k}") for k, t in EFFORTS.items()])
            rows.append(back)
            html = (f"🤖 <b>Ассистент</b>\nСейчас: {esc(self._assistant())}\n\n"
                    "Выберите, кто отвечает, и модель. Меняется сразу; новый ассистент получит материалы, скрины "
                    "и прошлые ответы со следующим вопросом.")
        elif name == "stt":
            chain = s.stt_chain()
            pinned = w.session.pinned if w.session else ""
            now = w.whisper_chip.full if w.session else ""
            from recapybara.ui.stt_view import chip_text
            if w.session:
                rows = [[b(tick(not pinned) + "🔁 По порядку", "stt:auto")]]
                rows += [[b(tick(pinned == e) + "📌 " + STT_NAMES[e] + self._stt_note(e), f"stt:{e}")]
                         for e in s.stt_order]
                html = (f"🎧 <b>Распознавание речи</b>\nСейчас: {esc(chip_text(now)) if now else '—'}\n"
                        f"Порядок: {' → '.join(STT_NAMES[e] for e in chain) or 'всё выключено'}\n\n"
                        "«По порядку» — первый работающий из списка. Закреплённый 📌 способ слушает, пока работает.")
            else:
                rows = [[b(tick(chain[:1] == [e]) + STT_NAMES[e] + self._stt_note(e), f"stt:{e}")]
                        for e in s.stt_order]
                html = (f"🎧 <b>Распознавание речи</b>\n"
                        f"Порядок: {' → '.join(STT_NAMES[e] for e in chain) or 'всё выключено'}\n\n"
                        "Нажмите способ, чтобы он стал первым в списке.")
            rows.append(back)
        elif name == "ctx":
            a, sh = s.minutes, s.tg_show_minutes
            rows = [[b("— ассистенту с каждым вопросом —", "ctx:none")]]
            rows += [[b(("✓ " if m == a else "") + self._span(m), f"ctx:a:{m}") for m in ASK_MINUTES[i:i + 4]]
                     for i in range(0, len(ASK_MINUTES), 4)]
            rows.append([b("— кнопка «📝 Транскрипт» показывает —", "ctx:none")])
            rows += [[b(("✓ " if m == sh else "") + self._span(m), f"ctx:s:{m}") for m in SHOW_MINUTES[i:i + 4]]
                     for i in range(0, len(SHOW_MINUTES), 4)]
            rows.append(back)
            html = ("⏱ <b>Транскрипт</b>\n"
                    f"🤖 Ассистенту с каждым вопросом: <b>{'весь' if not a else 'последние ' + self._span(a)}</b>\n"
                    f"📝 Кнопка «Транскрипт» показывает: <b>{'весь' if not sh else 'последние ' + self._span(sh)}</b>\n\n"
                    "Первое — то же, что «мин» в окне программы: меняется и там.")
        elif name == "clear":
            answers = sum(1 for e in w.history if not e.get("forgot"))
            shots = len(w.shots)
            known = w.session.transcript_counts()[0] if w.session else 0
            rows = [[b("🧠 Забыть прошлые ответы", "clr:answers")],
                    [b("🗑 Убрать ответы и с экрана", "clr:hide")],
                    [b("📝 Забыть транскрипт", "clr:transcript")],
                    [b(f"📸 Очистить скрины ({shots})", "clr:shots")],
                    [b(("✅ " if s.tg_fresh else "⬜️ ") + "Каждый вопрос отсюда — с чистого листа", "set:fresh:clear")],
                    back]
            html = ("🧹 <b>Очистить</b>\n"
                    f"Ассистент помнит: ответов {answers}, фраз транскрипта {known}, скринов {shots}.\n\n"
                    "• <b>Забыть ответы</b> — новый диалог: на экране ответы остаются, материалы тоже.\n"
                    "• <b>Убрать с экрана</b> — забыть и стереть ответы в окне программы.\n"
                    "• <b>Забыть транскрипт</b> — ассистент не опирается на то, что было сказано раньше.")
        else:
            rows = [[b("🤖 Ассистент и модель", "p:ai")], [b("🎧 Распознавание речи", "p:stt")],
                    [b(f"⏱ Транскрипт: ассистенту {self._span(s.minutes)} · показ {self._span(s.tg_show_minutes)}",
                       "p:ctx")],
                    [b(("✅ " if s.tg_quiet else "⬜️ ") + "Не открывать окно на ПК", "set:quiet")],
                    [b(("✅ " if s.tg_auto_send else "⬜️ ") + "Присылать ответы, заданные на ПК", "set:auto")],
                    [b(("✅ " if s.tg_fresh else "⬜️ ") + "Вопрос отсюда — с чистого листа", "set:fresh")]]
            if w.session:
                rows.append([b("🧹 Очистить…", "p:clear")])
            from recapybara.ui.stt_view import chip_text
            stt = chip_text(w.whisper_chip.full) if w.session and w.whisper_chip.full else \
                " → ".join(STT_NAMES[e] for e in s.stt_chain()) or "выключено"
            html = (f"⚙️ <b>Управление</b>\n"
                    f"🤖 {esc(self._assistant())}\n"
                    f"🎧 {esc(stt)}\n"
                    f"🪟 Окно на ПК при вопросе отсюда: {'не открывается' if s.tg_quiet else 'открывается'}")
        if name == "clear" and not w.session:
            rows, html = [back], "🧹 <b>Очистить</b>\n\nЗапись не идёт: очищать нечего."
        if done:
            html = f"{html}\n\n{done}"
        return html, {"inline_keyboard": rows}

    def _models(self, provider: str) -> list[tuple[str, str]]:
        from recapybara.core.settings import CHATGPT_MODELS_DEFAULT, CLAUDE_MODELS
        s = self.s
        if provider == "gemini":
            models = [tuple(m) for m in s.gemini_models] or [(s.gemini_model, s.gemini_model)]
        elif provider == "chatgpt":
            models = [tuple(m) for m in s.chatgpt_models] or [tuple(m) for m in CHATGPT_MODELS_DEFAULT]
        else:
            return [(k, v) for k, v in CLAUDE_MODELS.items() if k not in s.claude_hidden or k == s.claude_model]
        return [(mid, self.win._model_label(provider, mid)) for mid, _name in models]

    def _stt_note(self, e: str) -> str:
        s = self.s
        if e == "gemini" and not s.gemini_api_key:
            return " · нет ключа"
        if e == "groq" and not s.groq_api_key:
            return " · нет ключа"
        return " · выкл" if e in s.stt_off else ""

    def _on_panel_button(self, q: dict, data: str, mid: int | None) -> None:
        w, s = self.win, self.s
        kind, _, arg = data.partition(":")
        page, note, alert = "main", "", ""
        if kind == "p":
            page = arg
        elif kind == "set":
            flag, _, back = arg.partition(":")
            name = {"quiet": "tg_quiet", "auto": "tg_auto_send", "fresh": "tg_fresh"}.get(flag)
            if name:
                w._set_tg_flag(name, not getattr(s, name))
            page = back or "main"
        elif kind == "ai":
            page = "ai"
            sub, _, val = arg.partition(":")
            if sub == "p":
                if val == "gemini" and not s.gemini_api_key:
                    alert = "Ключ Gemini не указан: добавьте его в настройках программы."
                else:
                    w._on_ai_switch(val, "", "")
            elif sub == "m":
                models = self._models(s.llm_provider)
                if val.isdigit() and int(val) < len(models):
                    w._on_ai_switch(s.llm_provider, models[int(val)][0], "")
            elif sub == "e":
                w._on_ai_switch(s.llm_provider, "", val)
        elif kind == "stt":
            page = "stt"
            if arg != "auto" and self._stt_note(arg).endswith("нет ключа"):
                alert = f"Для {STT_NAMES[arg]} нужен ключ: добавьте его в настройках программы."
            elif w.session:
                w._on_stt_pin("" if arg == "auto" else arg)
                note = "✅ Распознавание по порядку." if arg == "auto" else f"✅ Сейчас слушает {STT_NAMES[arg]}."
            else:
                order = [arg] + [e for e in s.stt_order if e != arg]
                off = [e for e in s.stt_off if e != arg]
                w._on_stt_switch(order, off, s.groq_model, s.whisper_model, s.groq_chunk, s.live_chunk)
        elif kind == "clr":
            page = "clear"
            if not w.session:
                pass
            elif arg == "answers":
                w._forget(False, True, False)
                note = "✅ Ассистент забыл прошлые ответы."
            elif arg == "hide":
                w._forget(False, True, True)
                note = "✅ Ответы забыты и убраны с экрана."
            elif arg == "transcript":
                w._forget(True, False, False)
                note = "✅ Ассистент забыл транскрипт до этой минуты."
            elif arg == "shots":
                w.clear_shots()
                note = "✅ Скрины очищены."
        elif kind == "sh":
            self._on_shots_button(q, arg, mid)
            return
        elif kind == "ctx":
            page = "ctx"
            sub, _, val = arg.partition(":")
            if val.lstrip("-").isdigit():
                m = int(val)
                if sub == "a" and m in ASK_MINUTES:
                    w.page.minutes.setValue(m)  # the window's box: saved by it, the same for the PC
                    s.minutes = m
                elif sub == "s" and m in SHOW_MINUTES:
                    s.tg_show_minutes = m
                    s.save()
        elif kind == "tr":
            if arg == "file":
                self.bot.answer_button(q["id"], "Отправляю файл")
                self._transcript_file()
                return
            self.bot.answer_button(q["id"])
            if arg.isdigit() and mid:
                if int(arg) in SHOW_MINUTES and int(arg) != s.tg_show_minutes:
                    s.tg_show_minutes = int(arg)  # the next «📝 Транскрипт» shows the same span
                    s.save()
                html, kb = self._transcript(int(arg))
                self.bot.edit(mid, html, kb)
            return
        self.bot.answer_button(q["id"], alert)
        if alert:
            return
        if mid:
            html, kb = self._panel(page, note)
            self.bot.edit(mid, html, kb)

    # ---------- screenshots ----------
    def _shots_panel(self) -> tuple[str, dict]:
        w, b = self.win, self._btn
        rows = [[b("📸 Сделать скрин", "sh:snap")]]
        if not w.session:
            return "📸 <b>Скрины</b>\n\nЗапись не идёт.", {"inline_keyboard": []}
        shots = w.shots
        lines = []
        for i, sh in enumerate(shots):
            st = w._shot_state(sh)
            icon, what = SHOT_STATES.get(st, ("•", ""))
            src = f" · из «{sh['ask']}»" if sh.get("ask") else ""
            lines.append(f"{icon} <code>{sh['time'][:5]}</code>{esc(src)} — {what}")
            rows.append([b(f"{icon} {sh['time'][:5]}{' · из ответа' if sh.get('ask') else ''}", f"sh:t:{i}:{sh['time']}"),
                         b("🖼 Открыть", f"sh:v:{i}:{sh['time']}")])
        if shots:
            rows.append([b("🖼 Показать все", "sh:all"), b("🗑 Очистить", "sh:clear")])
        pending = sum(1 for sh in shots if w._shot_state(sh) == "pending")
        head = (f"📸 <b>Скрины в контексте: {len(shots)}</b>" + (f" · уйдут: {pending}" if shots else "") +
                "\n\n" + ("\n".join(lines) if lines else "Пока нет ни одного. «Сделать скрин» снимет экран "
                          "компьютера: ассистент увидит его со следующим вопросом.") +
                ("\n\nНажмите на время, чтобы выбрать скрин или убрать его из следующего вопроса." if shots else ""))
        return head, {"inline_keyboard": rows}

    def _remember_shots_panel(self, msg) -> None:
        if msg:
            self._shots_mid = msg["message_id"]
            self._shots_shown = self._shots_panel()[0]

    def shots_changed(self) -> None:
        """The window's screenshot strip changed: the panel in the chat follows."""
        if not (self.linked and self._shots_mid):
            return
        html, kb = self._shots_panel()
        if html != self._shots_shown:
            self._shots_shown = html
            self.bot.edit(self._shots_mid, html, kb)

    def _find_shot(self, arg: str) -> int:
        """sh:<op>:<index>:<time>: the index is checked by the time (old screenshots may have been dropped)."""
        parts = arg.split(":", 2)
        if len(parts) < 3 or not parts[1].isdigit():
            return -1
        i, t = int(parts[1]), parts[2]
        shots = self.win.shots
        if 0 <= i < len(shots) and shots[i]["time"] == t:
            return i
        return next((k for k, sh in enumerate(shots) if sh["time"] == t), -1)

    def _on_shots_button(self, q: dict, arg: str, mid: int | None) -> None:
        w = self.win
        if mid:
            self._shots_mid = mid
        if not w.session:
            self.bot.answer_button(q["id"], "Запись не идёт")
            return
        op = arg.split(":", 1)[0]
        if op == "snap":
            self.bot.answer_button(q["id"], "Снимаю экран…")
            w.snap_context()  # the panel refreshes itself when the screenshot arrives
        elif op == "clear":
            self.bot.answer_button(q["id"], "Скрины очищены")
            w.clear_shots()
        elif op == "t":
            i = self._find_shot(arg)
            self.bot.answer_button(q["id"], "" if i >= 0 else "Этого скрина уже нет")
            if i >= 0:
                w.resend_shot(i)
        elif op == "v":
            i = self._find_shot(arg)
            self.bot.answer_button(q["id"], "" if i >= 0 else "Этого скрина уже нет")
            if i >= 0:
                self._send_shots([i])
        elif op == "all":
            self.bot.answer_button(q["id"])
            self._send_shots(list(range(len(w.shots))))
        else:
            self.bot.answer_button(q["id"])
        self.shots_changed()

    def _send_shots(self, indexes: list[int]) -> None:
        import base64
        w = self.win
        items = []
        for i in indexes:
            sh = w.shots[i]
            icon, what = SHOT_STATES.get(w._shot_state(sh), ("", ""))
            src = f" · из ответа «{sh['ask']}»" if sh.get("ask") else ""
            items.append((base64.b64decode(sh["b64"]), f"{icon} Скрин {sh['time']}{esc(src)} — {what}"))
        if items:
            self.bot.action("upload_photo")
            self.bot.pictures(items)
