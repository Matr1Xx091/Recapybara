"""Session token spending and subscription limits: a small chip in the status row and a card that opens on click."""
import time
from datetime import datetime

from PySide6.QtCore import QPoint, QRectF, Qt, Signal
from PySide6.QtGui import QColor, QPainter
from PySide6.QtWidgets import (QFrame, QGridLayout, QHBoxLayout, QLabel, QPushButton, QSizePolicy, QVBoxLayout,
                               QWidget)

from recapybara.core.usage import (GROQ_ASD, GROQ_ASH, Bucket, GeminiUsage, GroqUsage, UsageStats, format_tokens,
                                   utilization)
from recapybara.ui import theme
from recapybara.ui.controls import ElidedLabel

DAYS = ["пн", "вт", "ср", "чт", "пт", "сб", "вс"]


def limit_color(v: float) -> str:
    return theme.OK if v < 0.7 else theme.WARN if v < 0.9 else theme.ERROR


def reset_text(ts) -> str:
    if not ts:
        return ""
    d = datetime.fromtimestamp(int(ts))
    now = datetime.now()
    if d.date() == now.date():
        return f"сброс в {d:%H:%M}"
    if (d.date() - now.date()).days == 1:
        return f"сброс завтра в {d:%H:%M}"
    return f"сброс {DAYS[d.weekday()]} {d:%d.%m} в {d:%H:%M}"


class MiniBar(QWidget):
    def __init__(self, height: int = 6, parent=None):
        super().__init__(parent)
        self.value = 0.0
        self.color = theme.OK
        self.setFixedHeight(height)
        self.setMinimumWidth(40)

    def set(self, value: float) -> None:
        self.value = max(0.0, min(1.0, value))
        self.color = limit_color(self.value)
        self.update()

    def paintEvent(self, _e) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        r = QRectF(self.rect())
        rad = r.height() / 2
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(theme.BORDER))
        p.drawRoundedRect(r, rad, rad)
        if self.value > 0:
            w = max(r.height(), r.width() * self.value)
            p.setBrush(QColor(self.color))
            p.drawRoundedRect(QRectF(r.x(), r.y(), w, r.height()), rad, rad)


def minutes_text(seconds: float) -> str:
    m = seconds / 60
    if m < 1:
        return f"{round(seconds)} с"
    if m < 100:
        return f"{m:.0f} мин"
    return f"{m / 60:.1f} ч".replace(".", ",").replace(",0 ", " ")


class UsageChip(QWidget):
    """«Claude 62% · Groq 12%» in the status row; click opens the details."""

    clicked = Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.bar = MiniBar(5)
        self.bar.setFixedWidth(30)
        self.label = ElidedLabel("Расход", min_chars=9)
        self.label.setObjectName("faint")
        self.groq_bar = MiniBar(5)
        self.groq_bar.setFixedWidth(30)
        self.groq_label = ElidedLabel(min_chars=8)
        self.groq_label.setObjectName("faint")
        lay = QHBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(6)
        lay.addWidget(self.bar)
        lay.addWidget(self.label)
        lay.addSpacing(8)
        lay.addWidget(self.groq_bar)
        lay.addWidget(self.groq_label)
        self.groq_bar.hide()
        self.groq_label.hide()
        # short numbers matter most: in a narrow row the long model texts on the left give way first
        self.setSizePolicy(QSizePolicy.Policy.Minimum, QSizePolicy.Policy.Preferred)
        self.setToolTip("Расход и лимиты ассистента и Groq: нажмите, чтобы посмотреть подробно")

    def update_from(self, stats: UsageStats, groq: GroqUsage | None = None, groq_on: bool = False,
                    provider: str = "claude", gemini: GeminiUsage | None = None, gemini_model: str = "") -> None:
        tokens = stats.total_tokens()
        parts = []
        if provider == "gemini" and gemini is not None:
            v = gemini.day_share(gemini_model)
            n = gemini.today(gemini_model)
            if gemini.key_problem:
                parts.append("Gemini: ключ")
            elif gemini.limited(gemini_model):
                v = 1.0
                parts.append(f"Gemini до {datetime.fromtimestamp(gemini.limited_till(gemini_model)):%H:%M}")
            elif v is not None:
                parts.append(f"Gemini {round(v * 100)}%")
            else:
                parts.append(f"Gemini · {n} запр.")
        else:
            v = stats.five_hour()
            if v is not None:
                parts.append(f"{'ChatGPT' if provider == 'chatgpt' else 'Claude'} {round(v * 100)}%")
            elif tokens:
                parts.append(format_tokens(tokens) + " ток.")
        if v is not None:
            self.bar.set(v)
        self.bar.setVisible(v is not None)
        self.label.setText(" · ".join(parts) or "Расход")
        show = groq is not None and (groq_on or groq.used_anything())
        self.groq_bar.setVisible(show)
        self.groq_label.setVisible(show)
        if show:
            w = groq.worst()
            self.groq_bar.set(w)
            if groq.key_problem:
                self.groq_label.setText("Groq: ключ")
            elif groq.limited():
                self.groq_label.setText(f"Groq до {datetime.fromtimestamp(groq.limited_until):%H:%M}")
            else:
                self.groq_label.setText(f"Groq {round(w * 100)}%")
        full = " · ".join(parts + ([self.groq_label.text()] if show else []))
        self.setToolTip(f"{full or 'Расход'}\nНажмите, чтобы посмотреть расход и лимиты подробно")

    def mouseReleaseEvent(self, e) -> None:
        if e.button() == Qt.MouseButton.LeftButton:
            self.clicked.emit()


def short_model(mid: str) -> str:
    """gemini-3.8-flash -> «3.8 Flash», gemini-3.5-flash-lite -> «3.5 Flash-Lite»."""
    words = [p if p[:1].isdigit() else p.capitalize() for p in mid.removeprefix("gemini-").split("-")]
    return " ".join(words).replace("Flash Lite", "Flash-Lite") or mid


def _usage_cell(used: int, cap: int | None, fmt) -> QWidget:
    """«3 / 15» over a thin bar when the limit is known, just the number otherwise."""
    w = QWidget()
    lay = QVBoxLayout(w)
    lay.setContentsMargins(0, 0, 0, 0)
    lay.setSpacing(2)
    if cap:
        share = min(1.0, used / cap)
        t = QLabel(f"{fmt(used)} / {fmt(cap)}")
        t.setStyleSheet(f"color: {limit_color(share) if used else theme.MUTED}; font-size: 9pt;")
        t.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        lay.addWidget(t)
        bar = MiniBar(3)
        bar.set(share)
        bar.setFixedWidth(52)
        lay.addWidget(bar, 0, Qt.AlignmentFlag.AlignRight)
        w.setToolTip(f"Использовано {fmt(used)} из {fmt(cap)}")
    else:
        t = QLabel(fmt(used))
        t.setStyleSheet(f"color: {theme.MUTED}; font-size: 9pt;")
        t.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        lay.addWidget(t)
        w.setToolTip("Лимит пока неизвестен: программа узнает его, когда Google сообщит о нём")
    return w


def fit_height(w: QWidget) -> None:
    """adjustSize() underestimates wrapped labels in a fixed-width popup: size it by height-for-width."""
    lay = w.layout()
    lay.activate()
    h = lay.totalHeightForWidth(w.width()) if lay.hasHeightForWidth() else lay.totalSizeHint().height()
    w.setFixedHeight(max(h, lay.totalMinimumSize().height()))


def _label(text: str = "", name: str = "") -> QLabel:
    l = QLabel(text)
    if name:
        l.setObjectName(name)
    return l


class UsagePopup(QWidget):
    """Card with the details. A frameless popup with transparent corners, closes on a click outside."""

    refresh = Signal()

    def __init__(self, parent=None):
        super().__init__(parent, Qt.WindowType.Popup | Qt.WindowType.FramelessWindowHint
                         | Qt.WindowType.NoDropShadowWindowHint)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.outer = QVBoxLayout(self)
        self.outer.setContentsMargins(0, 0, 0, 0)
        self.card = None
        self._anchor: QWidget | None = None
        self.setFixedWidth(370)
        self._building = self._new_card()
        self._swap()

    def _new_card(self) -> QFrame:
        card = QFrame()
        card.setObjectName("usageCard")
        card.setStyleSheet(f"QFrame#usageCard {{ background: {theme.SURFACE}; border: 1px solid "
                           f"{theme.BORDER_STRONG}; border-radius: 12px; }}")
        card.setFixedWidth(370)
        self.body = QVBoxLayout(card)
        self.body.setContentsMargins(16, 14, 16, 14)
        self.body.setSpacing(8)
        return card

    def _clear(self) -> None:
        """Content is built into a fresh card that replaces the old one in one step (see _swap): rebuilding in place
        while the popup is open mixed old and new rows on screen for a moment (the probe of the limits refills
        the card right after it opens)."""
        self._building = self._new_card()

    def _swap(self) -> None:
        new, old = self._building, self.card
        self.setUpdatesEnabled(False)
        try:
            if old is not None:
                self.outer.removeWidget(old)
                old.hide()
                old.deleteLater()
            self.outer.addWidget(new)
            new.show()
            self.card = new
            fit_height(self)
            if self.isVisible() and self._anchor is not None:
                self._place(self._anchor)
        finally:
            self.setUpdatesEnabled(True)
        self.update()

    def _limit_block(self, title: str, value: float, right: str, sub: str, color: str | None = None) -> None:
        b = self.body
        head = QHBoxLayout()
        head.addWidget(_label(title, "muted"))
        head.addStretch(1)
        pct = _label(right)
        pct.setStyleSheet(f"color: {color or limit_color(value)}; font-weight: 600;")
        head.addWidget(pct)
        b.addLayout(head)
        bar = MiniBar(7)
        bar.set(value)
        if color:
            bar.color = color
        b.addWidget(bar)
        if sub:
            b.addWidget(_label(sub, "faint"))

    def _groq_section(self, g: GroqUsage, mode: str, engine: str) -> None:
        b = self.body
        sep = QFrame()
        sep.setFixedHeight(1)
        sep.setStyleSheet(f"background: {theme.BORDER};")
        b.addSpacing(4)
        b.addWidget(sep)
        b.addSpacing(4)
        head = QHBoxLayout()
        key_name = getattr(g, "key_name", "")
        head.addWidget(_label("Groq · распознавание речи" + (f" · «{key_name}»" if key_name else ""), "cardTitle"))
        head.addStretch(1)
        if g.key_problem:
            state, color = "ключ отклонён", theme.ERROR
        elif g.limited():
            state, color = f"пауза до {datetime.fromtimestamp(g.limited_until):%H:%M}", theme.WARN
        elif mode == "local":
            state, color = "выключен", theme.FAINT
        elif engine.startswith("Groq"):
            state, color = "работает", theme.OK
        else:
            state, color = "на подхвате", theme.MUTED
        pill = _label(state)
        pill.setStyleSheet(f"color: {color}; border: 1px solid {color}; border-radius: 9px; padding: 1px 8px;"
                           " font-size: 9pt;")
        head.addWidget(pill)
        b.addLayout(head)
        if g.limited() and mode == "auto":
            n = _label("Бесплатный лимит закончился: пока распознаёт ПК, потом программа сама вернётся на Groq.",
                       "faint")
            n.setWordWrap(True)
            b.addWidget(n)

        hour, day = g.billed(3600), g.billed(86400)
        self._limit_block("Звук за час", g.hour(), f"{minutes_text(hour)} из {minutes_text(GROQ_ASH)}",
                          f"осталось ≈{minutes_text(max(0, GROQ_ASH - hour))}")
        self._limit_block("Звук за сутки", g.day(), f"{minutes_text(day)} из {minutes_text(GROQ_ASD)}",
                          f"осталось ≈{minutes_text(max(0, GROQ_ASD - day))}")
        rq = g.requests()
        if rq is not None:
            used = g.limit_requests - g.remaining_requests if rq else 0
            sub = reset_text(g.requests_reset_at) if g.requests_reset_at > time.time() else ""
            self._limit_block("Запросы за сутки", rq, f"{used} из {g.limit_requests}", sub)
        sess = (f"В этой сессии: {g.session_requests} запр. · {minutes_text(g.session_audio)} речи"
                if g.session_requests else "В этой сессии запросов к Groq ещё не было")
        b.addWidget(_label(sess, "faint"))
        note = _label("Звук — подсчёт программы (каждый запрос Groq считается минимум за 10 с). "
                      "Запросы — данные Groq.", "faint")
        note.setWordWrap(True)
        b.addWidget(note)

    def _gemini_section(self, g: GeminiUsage, model: str, formula_model: str, formulas_on: bool) -> None:
        b = self.body
        b.addSpacing(6)
        head = QHBoxLayout()
        plan = g.plan()
        plan_name = {"free": "бесплатный план", "tier1": "Tier 1", "tier2": "Tier 2", "tier3": "Tier 3",
                     "paid": "платный план"}.get(plan, plan)
        key_name = getattr(g, "key_name", "")
        title = _label(f"Лимиты Gemini · {plan_name}" + (f" · «{key_name}»" if key_name else ""), "cardTitle")
        title.setToolTip("План выбирается в настройках → Ассистент → «План»"
                         + ("; в режиме «Авто» он определён по ответам Google" if g.tier == "auto" else ""))
        head.addWidget(title)
        head.addStretch(1)
        if g.key_problem:
            state, color = "ключ отклонён", theme.ERROR
        elif g.limited(model):
            state, color = f"лимит до {datetime.fromtimestamp(g.limited_till(model)):%H:%M}", theme.WARN
        else:
            state, color = "работает", theme.OK
        pill = _label(state)
        pill.setStyleSheet(f"color: {color}; border: 1px solid {color}; border-radius: 9px; padding: 1px 8px;"
                           " font-size: 9pt;")
        head.addWidget(pill)
        b.addLayout(head)
        # «Лимиты по моделям», like aistudio.google.com/rate-limit: the busiest minute of the last hour (RPM, TPM)
        # and today's requests (RPD) next to each model's limit
        roles: dict[str, list[str]] = {}
        for mid, role in [(model, "ответы")] + ([(formula_model, "формулы")] if formulas_on and formula_model else []):
            roles.setdefault(g.resolve(mid), []).append(role)
        for mid in g.models_today():
            roles.setdefault(mid, [])
        reset = reset_text(g.next_reset())
        grid = QGridLayout()
        grid.setHorizontalSpacing(10)
        grid.setVerticalSpacing(6)
        for col, (text, tip) in enumerate((("Модель", ""), ("RPM", "Запросов в минуту: пик за последний час / лимит"),
                                           ("TPM", "Токенов в минуту: пик за последний час / лимит"),
                                           ("RPD", f"Запросов за сегодня / лимит в день ({reset})"))):
            h = _label(text, "faint")
            h.setToolTip(tip)
            if col:
                h.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
            grid.addWidget(h, 0, col)
        for r, (mid, rl) in enumerate(roles.items(), start=1):
            name = QWidget()
            nl = QVBoxLayout(name)
            nl.setContentsMargins(0, 0, 0, 0)
            nl.setSpacing(0)
            nm = _label(short_model(mid))
            nm.setToolTip(mid)
            nl.addWidget(nm)
            if rl:
                nl.addWidget(_label(" · ".join(rl), "faint"))
            grid.addWidget(name, r, 0)
            lim = g.lim(mid)
            rpm, tpm = g.peak(mid)
            for col, (used, cap, fmt) in enumerate(((rpm, lim.get("minute"), str), (tpm, lim.get("tokens"), format_tokens),
                                                    (g.today(mid), lim.get("day"), str)), start=1):
                grid.addWidget(_usage_cell(used, cap, fmt), r, col)
        grid.setColumnStretch(0, 1)
        b.addLayout(grid)
        sess = (f"В этой сессии: {g.session_requests} запр." if g.session_requests
                else "В этой сессии запросов к Gemini ещё не было")
        b.addWidget(_label(sess, "faint"))
        stale = g.stale_limits()
        if stale:
            warn = _label(f"Лимиты в программе устарели: Google ответил другими цифрами для "
                          f"{', '.join(short_model(m) for m in stale[:3])}. Лучше обновить данные по таблице в AI Studio "
                          f"(сейчас показаны цифры из ответа Google).", "")
            warn.setStyleSheet(f"color: {theme.WARN};")
            warn.setWordWrap(True)
            b.addWidget(warn)
        if plan != "free":
            paid = _label("Платный план: каждый запрос списывается со счёта Google Cloud.", "")
            paid.setStyleSheet(f"color: {theme.WARN};")
            paid.setWordWrap(True)
            b.addWidget(paid)
        note = _label(f"RPM и TPM — самая загруженная минута за последний час, RPD — запросы за сегодня; дневные "
                      f"лимиты сбрасываются в полночь по тихоокеанскому времени ({reset}). Бесплатные лимиты "
                      'встроены по данным AI Studio, остальные программа узнаёт из ответа Google. <a href="https://aistudio.google.com/rate-limit" '
                      'style="color:#9aa4ff">Открыть в AI Studio</a>', "faint")
        note.setWordWrap(True)
        note.setOpenExternalLinks(True)
        b.addWidget(note)

    def fill(self, stats: UsageStats, formulas_on: bool, checking: bool, groq: GroqUsage | None = None,
             mode: str = "local", engine: str = "", provider: str = "claude", gemini: GeminiUsage | None = None,
             gemini_model: str = "", formula_model: str = "") -> None:
        self._clear()
        b = self.body
        ai = {"gemini": "Gemini", "chatgpt": "ChatGPT"}.get(provider, "Claude")
        b.addWidget(_label("Расход в этой сессии", "cardTitle"))
        grid = QGridLayout()
        grid.setHorizontalSpacing(12)
        grid.setVerticalSpacing(5)

        def row(r: int, title: str, value: str, faint: bool = False) -> None:
            t = _label(title, "muted")
            v = _label(value, "faint" if faint else "")
            v.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
            grid.addWidget(t, r, 0)
            grid.addWidget(v, r, 1)

        def bucket_text(x: Bucket, unit: tuple[str, str, str]) -> str:
            n = x.turns
            word = unit[0] if n % 10 == 1 and n % 100 != 11 else unit[1] if 2 <= n % 10 <= 4 and not \
                12 <= n % 100 <= 14 else unit[2]
            return f"{format_tokens(x.tokens)} ток. · {n} {word}"

        r = 0
        row(r, f"Ответы {ai}", bucket_text(stats.answers, ("ответ", "ответа", "ответов"))
            if stats.answers.turns else "пока не было", not stats.answers.turns)
        r += 1
        if stats.materials.turns:
            row(r, "Изучение материалов", f"{format_tokens(stats.materials.tokens)} ток.")
            r += 1
        if formulas_on or stats.formulas.turns:
            row(r, "Умные формулы", bucket_text(stats.formulas, ("пакет", "пакета", "пакетов"))
                if stats.formulas.turns else "пока не было", not stats.formulas.turns)
        else:
            row(r, "Умные формулы", "выключены", True)
        r += 1
        line = QFrame()
        line.setFixedHeight(1)
        line.setStyleSheet(f"background: {theme.BORDER};")
        grid.addWidget(line, r, 0, 1, 2)
        r += 1
        total = _label(f"{format_tokens(stats.total_tokens())} ток.")
        total.setStyleSheet("font-weight: 600;")
        total.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        grid.addWidget(_label("Всего", "muted"), r, 0)
        grid.addWidget(total, r, 1)
        b.addLayout(grid)
        cache = stats.answers.cache_read + stats.materials.cache_read + stats.formulas.cache_read
        note = []
        if cache:
            note.append(f"Ещё {format_tokens(cache)} ток. {ai} перечитал из кэша (материалы, прошлые вопросы): "
                        "лимит они почти не тратят.")
        if stats.total_cost() and provider == "claude":
            c = stats.total_cost()
            price = f"≈ ${c:.2f}" if c >= 0.01 else "меньше цента"
            note.append(f"По ценам API это было бы {price}, по подписке отдельно не платится.")
        if note:
            n = _label(" ".join(note), "faint")
            n.setWordWrap(True)
            b.addWidget(n)

        if provider == "gemini" and gemini is not None:
            self._gemini_section(gemini, gemini_model, formula_model, formulas_on)
            if groq is not None and (mode != "local" or groq.used_anything()):
                self._groq_section(groq, mode, engine)
            self._swap()
            return
        b.addSpacing(6)
        b.addWidget(_label(f"Лимит подписки {ai}", "cardTitle"))
        names = {"five_hour": "5 часов", "seven_day": "Неделя", "seven_day_opus": "Неделя · Opus",
                 "seven_day_sonnet": "Неделя · Sonnet"}
        shown = 0
        for key, title in names.items():
            v = utilization(stats.limits.get(key))
            if v is None:
                continue
            w = stats.limits[key]
            head = QHBoxLayout()
            head.addWidget(_label(title, "muted"))
            head.addStretch(1)
            pct = _label(f"{round(v * 100)}% использовано")
            pct.setStyleSheet(f"color: {limit_color(v)}; font-weight: 600;")
            head.addWidget(pct)
            b.addLayout(head)
            bar = MiniBar(7)
            bar.set(v)
            b.addWidget(bar)
            sub = f"осталось {max(0, 100 - round(v * 100))}%"
            if w.get("resetsAt"):
                sub += " · " + reset_text(w["resetsAt"])
            if w.get("status") == "rejected":
                sub = "лимит исчерпан · " + reset_text(w.get("resetsAt"))
            b.addWidget(_label(sub, "faint"))
            shown += 1
        if not shown:
            b.addWidget(_label("Проверяю…" if checking else "Данных пока нет: они придут с первым запросом.", "faint"))
        foot = QHBoxLayout()
        when = (f"Обновлено в {datetime.fromtimestamp(stats.limits_at):%H:%M}" if stats.limits_at else "")
        if checking:
            when = "Проверяю лимит…"
        foot.addWidget(_label(when, "faint"), 1)
        btn = QPushButton("Обновить")
        btn.setEnabled(not checking)
        btn.setToolTip("Codex прочитает лимит подписки из аккаунта: без запроса к модели, бесплатно"
                       if provider == "chatgpt" else
                       "Короткий запрос к Claude Haiku, чтобы узнать текущий лимит (расход почти нулевой)")
        btn.clicked.connect(self.refresh)
        foot.addWidget(btn)
        b.addLayout(foot)
        if groq is not None and (mode != "local" or groq.used_anything()):
            self._groq_section(groq, mode, engine)
        self._swap()

    def hideEvent(self, e) -> None:
        super().hideEvent(e)
        self.hidden_at = time.monotonic()

    def _place(self, anchor: QWidget) -> None:
        pos = anchor.mapToGlobal(QPoint(0, anchor.height() + 6))
        screen = anchor.screen().availableGeometry()
        x = max(screen.left() + 4, min(pos.x(), screen.right() - self.width() - 4))
        y = min(pos.y(), screen.bottom() - self.height() - 4)
        if (x, y) != (self.x(), self.y()):
            self.move(x, y)

    def show_under(self, anchor: QWidget) -> None:
        self._anchor = anchor
        self._place(anchor)
        self.show()


def stale(stats: UsageStats, seconds: int = 300) -> bool:
    return not stats.limits_at or time.time() - stats.limits_at > seconds
