"""Course materials: reading files from the materials folder and turning them into Claude content blocks.

Small PDFs and scans are sent as real documents (Claude sees pages with formulas and pictures),
large PDFs and office files as extracted text, images as images.
"""
import base64
import io
import re
import threading
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

from PIL import Image

TEXT_EXT = {".txt", ".md", ".markdown", ".csv", ".json", ".tex", ".py", ".c", ".cpp", ".h", ".hpp", ".cs",
            ".java", ".js", ".ts", ".html", ".css", ".sql", ".m", ".r", ".xml", ".yaml", ".yml", ".ini", ".log"}
IMAGE_EXT = {".png", ".jpg", ".jpeg", ".webp", ".bmp", ".gif"}
DOC_EXT = {".pdf", ".docx", ".pptx"}
SUPPORTED = TEXT_EXT | IMAGE_EXT | DOC_EXT

PDF_VISUAL_MAX_PAGES = 20
PDF_HARD_MAX_PAGES = 100
PDF_MAX_BYTES = 24 * 1024 * 1024
TEXT_MAX_CHARS = 300_000
TOKENS_PER_PDF_PAGE = 1800
TOKENS_PER_IMAGE = 1600
WARN_TOKENS = 150_000


@dataclass
class Material:
    rel: str
    kind: str  # text | pdf | image | error
    tokens: int
    note: str
    text: str = ""
    data: str = ""  # base64 for pdf / image
    media_type: str = ""
    error: str = ""
    blocks: list = field(default_factory=list)


def scan(folder: Path) -> list[str]:
    folder = Path(folder)
    if not folder.is_dir():
        return []
    out = []
    for p in sorted(folder.rglob("*"), key=lambda x: str(x).lower()):
        if p.is_file() and p.suffix.lower() in SUPPORTED and not p.name.startswith(("~$", ".")):
            out.append(p.relative_to(folder).as_posix())
    return out


def _estimate_text_tokens(text: str) -> int:
    return max(1, len(text) // 3)


def _read_text_file(path: Path) -> str:
    raw = path.read_bytes()
    for enc in ("utf-8-sig", "utf-8", "cp1251"):
        try:
            return raw.decode(enc)
        except UnicodeDecodeError:
            continue
    return raw.decode("utf-8", "replace")


def _docx_text(path: Path) -> str:
    import docx
    d = docx.Document(str(path))
    parts = [p.text for p in d.paragraphs if p.text.strip()]
    for table in d.tables:
        for row in table.rows:
            parts.append(" | ".join(c.text.strip() for c in row.cells))
    return "\n".join(parts)


def _pptx_text(path: Path) -> str:
    import pptx
    prs = pptx.Presentation(str(path))
    parts = []
    for i, slide in enumerate(prs.slides, 1):
        texts = []
        for shape in slide.shapes:
            if shape.has_text_frame:
                t = "\n".join(p.text for p in shape.text_frame.paragraphs if p.text.strip())
                if t:
                    texts.append(t)
            if getattr(shape, "has_table", False) and shape.has_table:
                for row in shape.table.rows:
                    texts.append(" | ".join(c.text.strip() for c in row.cells))
        if slide.has_notes_slide and slide.notes_slide.notes_text_frame.text.strip():
            texts.append("Заметки: " + slide.notes_slide.notes_text_frame.text.strip())
        parts.append(f"--- Слайд {i} ---\n" + "\n".join(texts))
    return "\n".join(parts)


def _image_b64(path: Path) -> tuple[str, str]:
    img = Image.open(path)
    img.load()
    if img.mode not in ("RGB", "L"):
        img = img.convert("RGB")
    if max(img.size) > 1568:
        img.thumbnail((1568, 1568), Image.LANCZOS)
    buf = io.BytesIO()
    img.save(buf, "JPEG", quality=88)
    return base64.b64encode(buf.getvalue()).decode(), "image/jpeg"


def _load(path: Path, rel: str) -> Material:
    ext = path.suffix.lower()
    if ext in IMAGE_EXT:
        data, mt = _image_b64(path)
        return Material(rel, "image", TOKENS_PER_IMAGE, "картинка", data=data, media_type=mt)
    if ext == ".pdf":
        import pypdf
        reader = pypdf.PdfReader(str(path))
        pages = len(reader.pages)
        text = "\n".join((pg.extract_text() or "") for pg in reader.pages[:400])
        sparse = len(text.strip()) < 150 * max(1, pages)
        size = path.stat().st_size
        if (pages <= PDF_VISUAL_MAX_PAGES or (sparse and pages <= PDF_HARD_MAX_PAGES)) and size <= PDF_MAX_BYTES:
            return Material(rel, "pdf", pages * TOKENS_PER_PDF_PAGE, f"PDF, {pages} стр., целиком",
                            data=base64.b64encode(path.read_bytes()).decode(), media_type="application/pdf")
        if not text.strip():
            return Material(rel, "error", 0, "PDF без текста", error="скан слишком большой, текста нет")
        text = text[:TEXT_MAX_CHARS]
        return Material(rel, "text", _estimate_text_tokens(text), f"PDF, {pages} стр., только текст", text=text)
    if ext == ".docx":
        text = _docx_text(path)
    elif ext == ".pptx":
        text = _pptx_text(path)
    else:
        text = _read_text_file(path)
    truncated = len(text) > TEXT_MAX_CHARS
    text = text[:TEXT_MAX_CHARS]
    if not text.strip():
        return Material(rel, "error", 0, "пустой файл", error="в файле нет текста")
    note = {".docx": "Word", ".pptx": "презентация"}.get(ext, "текст") + (", обрезан" if truncated else "")
    return Material(rel, "text", _estimate_text_tokens(text), note, text=text)


_cache: dict[tuple, Material] = {}
_cache_lock = threading.Lock()


def load(folder: Path, rel: str) -> Material:
    path = Path(folder) / rel
    try:
        st = path.stat()
    except OSError:
        return Material(rel, "error", 0, "нет файла", error="файл не найден")
    key = (str(path), st.st_mtime_ns, st.st_size)
    with _cache_lock:
        if key in _cache:
            return _cache[key]
    try:
        m = _load(path, rel)
    except Exception as e:  # noqa: BLE001 - a broken file must not break the session
        m = Material(rel, "error", 0, "ошибка чтения", error=str(e)[:200])
    with _cache_lock:
        _cache[key] = m
    return m


def load_many(folder: Path, rels: list[str]) -> list[Material]:
    return [load(folder, r) for r in rels]


def total_tokens(materials: list[Material]) -> int:
    return sum(m.tokens for m in materials if m.kind != "error")


def build_warmup_content(materials: list[Material]) -> list[dict]:
    blocks: list[dict] = [{"type": "text", "text":
                           "Это материалы курса/встречи, которые я подготовил заранее. Внимательно изучи их: "
                           "дальше во время лекции я буду присылать транскрипт и скриншоты и задавать вопросы. "
                           "Опирайся на эти материалы, когда вопрос к ним относится."}]
    if any(m.note == "транскрипт" for m in materials):
        blocks.append({"type": "text", "text":
                       "Среди материалов есть транскрипты прошлых лекций (автоматическое распознавание речи, "
                       "возможны ошибки в словах; «Они» — лектор и другие люди, «Я» — я). По ним видно, что уже "
                       "прошли и как лектор объясняет: опирайся на них, когда вопрос связан с прошлыми темами."})
    for m in materials:
        if m.note == "транскрипт":
            blocks.append({"type": "text", "text": f"=== Транскрипт: {m.rel} ===\n{m.text}"})
        elif m.kind == "text":
            blocks.append({"type": "text", "text": f"=== Файл: {m.rel} ===\n{m.text}"})
        elif m.kind == "pdf":
            blocks.append({"type": "text", "text": f"=== Файл: {m.rel} (PDF ниже) ==="})
            blocks.append({"type": "document", "source": {"type": "base64", "media_type": m.media_type,
                                                          "data": m.data}, "title": m.rel})
        elif m.kind == "image":
            blocks.append({"type": "text", "text": f"=== Файл: {m.rel} (изображение ниже) ==="})
            blocks.append({"type": "image", "source": {"type": "base64", "media_type": m.media_type,
                                                       "data": m.data}})
    blocks.append({"type": "text", "text": "Не пересказывай материалы. Ответь одним словом: Готово."})
    return blocks


def format_tokens(n: int) -> str:
    if n < 1000:
        return f"≈{max(n, 1)} токенов"
    return f"≈{n / 1000:.1f} тыс. токенов" if n < 10_000 else f"≈{n // 1000} тыс. токенов"


# ---------- transcripts of past lectures ----------
TRANSCRIPT_LINE = re.compile(r"^\[(\d\d):(\d\d):(\d\d)\] ([^:]{1,20}): (.*)$")
MONTHS_GEN = ("января", "февраля", "марта", "апреля", "мая", "июня", "июля", "августа", "сентября", "октября",
              "ноября", "декабря")
MONTHS_SHORT = ("янв", "фев", "мар", "апр", "мая", "июн", "июл", "авг", "сен", "окт", "ноя", "дек")
WEEKDAYS = ("понедельник", "вторник", "среда", "четверг", "пятница", "суббота", "воскресенье")


@dataclass
class Lecture:
    """One saved transcript (transcripts/2026-12-15_10-33-51.txt)."""
    name: str            # file name: the key that is remembered in the settings
    started: datetime
    seconds: int
    phrases: int
    words: int
    preview: str
    text: str            # compact text for the assistant: speaker paragraphs, no timestamps
    mtime: float

    @property
    def title(self) -> str:
        return f"Лекция {self.started:%d.%m.%Y, %H:%M}"

    @property
    def tokens(self) -> int:
        return _estimate_text_tokens(self.text)


def _parse_lecture(path: Path, started: datetime) -> Lecture:
    raw = _read_text_file(path)
    times, paras, words, preview = [], [], 0, ""
    for line in raw.splitlines():
        m = TRANSCRIPT_LINE.match(line.strip())
        if not m:
            continue
        h, mi, se, who, text = m.groups()
        text = text.strip()
        if not text:
            continue
        times.append(int(h) * 3600 + int(mi) * 60 + int(se))
        words += len(text.split())
        if not preview and len(text.split()) >= 3:
            preview = text
        if paras and paras[-1][0] == who:
            paras[-1][1].append(text)
        else:
            paras.append((who, [text]))
    seconds = 0
    if len(times) > 1:
        seconds = (times[-1] - times[0]) % 86400
    body = "\n".join(f"{who}: {' '.join(parts)}" for who, parts in paras)
    return Lecture(path.name, started, seconds, len(times), words, preview, body[-TEXT_MAX_CHARS:],
                   path.stat().st_mtime)


_lectures: dict[tuple, Lecture] = {}


def scan_lectures(folder: Path) -> list[Lecture]:
    """Saved transcripts, newest first. Files that are not ours (other names, empty) are skipped."""
    folder = Path(folder)
    if not folder.is_dir():
        return []
    out = []
    for p in folder.glob("*.txt"):
        try:
            started = datetime.strptime(p.stem, "%Y-%m-%d_%H-%M-%S")
            st = p.stat()
        except (ValueError, OSError):
            continue
        key = (str(p), st.st_mtime_ns, st.st_size)
        lec = _lectures.get(key)
        if lec is None:
            try:
                lec = _parse_lecture(p, started)
            except OSError:
                continue
            _lectures[key] = lec
        if lec.phrases:
            out.append(lec)
    out.sort(key=lambda x: x.started, reverse=True)
    return out


def lecture_material(lec: Lecture) -> Material:
    return Material(lec.title, "text", lec.tokens, "транскрипт", text=lec.text)


def lecture_day(d: datetime, today: datetime | None = None) -> str:
    """«Сегодня», «Вчера», «Понедельник» (this week) or «15 декабря» / «15 декабря 2025»."""
    today = (today or datetime.now()).date()
    delta = (today - d.date()).days
    if delta == 0:
        return "Сегодня"
    if delta == 1:
        return "Вчера"
    if 1 < delta < 7:
        return WEEKDAYS[d.weekday()].capitalize()
    text = f"{d.day} {MONTHS_GEN[d.month - 1]}"
    return text if d.year == today.year else f"{text} {d.year}"


def format_duration(seconds: int) -> str:
    m = max(1, round(seconds / 60))
    return f"{m} мин" if m < 60 else f"{m // 60} ч {m % 60:02d} мин"
