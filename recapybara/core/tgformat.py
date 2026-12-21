"""Answers for Telegram: plain answers become Telegram HTML text, answers with formulas, tables or pictures become
images (ui/tg_render.py), because Telegram cannot show LaTeX."""
import html
import re

MAX_TEXT = 3900  # Telegram allows 4096 characters per message; tags count too

NEEDS_PICTURE = re.compile(
    r"\$[^$\n]+\$|\$\$|\\\(|\\\[|\\begin\{|```[ \t]*(mermaid|plot|chart|graph|svg)\b|"
    r"^\s*\|.+\|\s*$", re.MULTILINE | re.IGNORECASE)
# Python code becomes a picture in the answer panel only when it draws (graphics.js, isPlotting)
PLOT_CODE = re.compile(r"```[ \t]*(python|py)\b[^\n]*\n[\s\S]*?(matplotlib|\bplt\.|pyplot)", re.IGNORECASE)


def needs_picture(md: str) -> bool:
    """Formulas, tables, charts and diagrams: Telegram cannot show them as text."""
    return bool(NEEDS_PICTURE.search(md or "") or PLOT_CODE.search(md or ""))


def _inline(text: str) -> str:
    """Markdown inside one line -> Telegram HTML (escaped)."""
    codes: list[str] = []

    def keep(m):
        codes.append(f"<code>{html.escape(m.group(1))}</code>")
        return f"\x00{len(codes) - 1}\x00"

    text = re.sub(r"`([^`\n]+)`", keep, text)
    text = html.escape(text, quote=False)
    text = re.sub(r"\[([^\]\n]+)\]\((https?://[^)\s]+)\)", lambda m: f'<a href="{m.group(2)}">{m.group(1)}</a>', text)
    text = re.sub(r"\*\*(.+?)\*\*|__(.+?)__", lambda m: f"<b>{m.group(1) or m.group(2)}</b>", text)
    text = re.sub(r"(?<![\w*])\*(?!\s)([^*\n]+?)(?<!\s)\*(?![\w*])", r"<i>\1</i>", text)
    text = re.sub(r"(?<![\w_])_(?!\s)([^_\n]+?)(?<!\s)_(?![\w_])", r"<i>\1</i>", text)
    text = re.sub(r"~~(.+?)~~", r"<s>\1</s>", text)
    return re.sub(r"\x00(\d+)\x00", lambda m: codes[int(m.group(1))], text)


def to_html(md: str) -> str:
    out, code, lang = [], None, ""
    for line in (md or "").splitlines():
        fence = re.match(r"\s*```\s*([\w+-]*)", line)
        if fence:
            if code is None:
                code, lang = [], fence.group(1)
            else:
                cls = f' class="language-{lang}"' if lang else ""
                out.append(f"<pre><code{cls}>{html.escape(chr(10).join(code))}</code></pre>")
                code = None
            continue
        if code is not None:
            code.append(line)
            continue
        h = re.match(r"\s*#{1,6}\s+(.*)", line)
        if h:
            out.append(f"<b>{_inline(h.group(1).strip('# '))}</b>")
            continue
        if re.match(r"\s*(-{3,}|\*{3,}|_{3,})\s*$", line):
            out.append("──────────")
            continue
        li = re.match(r"(\s*)[-*+]\s+(.*)", line)
        if li:
            out.append("  " * (len(li.group(1)) // 2) + "• " + _inline(li.group(2)))
            continue
        q = re.match(r"\s*>\s?(.*)", line)
        if q:
            out.append(f"<blockquote>{_inline(q.group(1))}</blockquote>")
            continue
        out.append(_inline(line))
    if code is not None:
        out.append(f"<pre>{html.escape(chr(10).join(code))}</pre>")
    text = "\n".join(out)
    text = re.sub(r"</blockquote>\n<blockquote>", "\n", text)
    return re.sub(r"\n{3,}", "\n\n", text).strip()


def split_md(md: str, limit: int = MAX_TEXT) -> list[str]:
    """Splits an answer into parts that fit a message, between paragraphs (never inside a code block)."""
    parts, cur, in_code = [], [], False
    size = 0
    for para in re.split(r"(\n\s*\n)", md or ""):
        if para.count("```") % 2:
            in_code = not in_code
        if size + len(para) > limit and cur and not in_code:
            parts.append("".join(cur).strip())
            cur, size = [], 0
        while len(para) > limit:  # one huge paragraph: cut by lines
            cut = para.rfind("\n", 0, limit)
            cut = cut if cut > limit // 2 else limit
            parts.append(para[:cut])
            para = para[cut:]
        cur.append(para)
        size += len(para)
    if "".join(cur).strip():
        parts.append("".join(cur).strip())
    return parts or [""]


def esc(text: str) -> str:
    return html.escape(text or "", quote=False)
