// Clean copying from the transcript and answer pages.
// KaTeX renders every formula twice (visible HTML + hidden MathML), so a plain copy gives garbage like
// "x2x^2x2". Here formulas are copied as their LaTeX source in $...$, hidden helper text is dropped,
// and transcript lines become "[12:01:05] Они: текст".
(function () {
  const LABEL_SEP = ': ';

  function texOf(el) {
    const a = el.querySelector('annotation[encoding="application/x-tex"]');
    return a ? a.textContent.trim() : el.textContent;
  }

  function mathAncestor(node) {
    const el = node.nodeType === 1 ? node : node.parentElement;
    return el ? el.closest('.katex-display, .katex') : null;
  }

  function cleanFragment(root) {
    // pictures are copied as their source code block, a "drawing..." card is skipped
    root.querySelectorAll('.gfx-loading').forEach((x) => x.remove());
    root.querySelectorAll('figure.gfx').forEach((f) => {
      const code = f.querySelector('.gfx-src code');
      const pre = document.createElement('pre');
      pre.textContent = code ? '```' + (f.dataset.lang || '') + '\n' + code.textContent + '\n```' : '';
      f.replaceWith(pre);
    });
    root.querySelectorAll('.orig, .caret, .katex-mathml').forEach((x) => {
      // .katex-mathml is removed only after its TeX was taken (see below)
      if (!x.classList.contains('katex-mathml')) x.remove();
    });
    root.querySelectorAll('.katex-display').forEach((k) => k.replaceWith('\n$$' + texOf(k) + '$$\n'));
    root.querySelectorAll('.katex').forEach((k) => k.replaceWith('$' + texOf(k) + '$'));
    root.querySelectorAll('.katex-mathml').forEach((x) => x.remove());
  }

  function visibleText(root) {
    // innerText needs layout: render the fragment off-screen for a moment
    const box = document.createElement('div');
    box.style.cssText = 'position:fixed;left:-99999px;top:0;width:800px;white-space:normal;';
    box.appendChild(root);
    document.body.appendChild(box);
    const text = box.innerText;
    box.remove();
    return text;
  }

  function transcriptText(root) {
    const lines = root.querySelectorAll('.line');
    if (!lines.length) return null;
    return Array.from(lines).map((l) => {
      const t = l.querySelector('.time'), w = l.querySelector('.who'), x = l.querySelector('.text');
      const head = (t && t.textContent.trim() ? '[' + t.textContent.trim() + '] ' : '') +
                   (w && w.textContent.trim() ? w.textContent.trim() + LABEL_SEP : '');
      return head + (x ? x.textContent : l.textContent).replace(/\s+/g, ' ').trim();
    }).filter((s) => s.trim()).join('\n');
  }

  document.addEventListener('copy', (e) => {
    const sel = window.getSelection();
    if (!sel || sel.isCollapsed || !sel.rangeCount) return;
    const root = document.createElement('div');
    for (let i = 0; i < sel.rangeCount; i++) {
      const r = sel.getRangeAt(i).cloneRange();
      // a selection that starts or ends inside a formula takes the whole formula
      const a = mathAncestor(r.startContainer), b = mathAncestor(r.endContainer);
      if (a) r.setStartBefore(a);
      if (b) r.setEndAfter(b);
      root.appendChild(r.cloneContents());
    }
    cleanFragment(root);
    let text = transcriptText(root);
    if (text === null) text = visibleText(root);
    text = text.replace(/ /g, ' ').replace(/[ \t]+\n/g, '\n').replace(/\n{3,}/g, '\n\n').trim();
    if (!text) return;
    e.clipboardData.setData('text/plain', text);
    e.preventDefault();
  });
})();
