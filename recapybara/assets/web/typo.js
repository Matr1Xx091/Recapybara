// Russian/Ukrainian typography for answers: short words (в, и, к, на, по, не…) never stay alone at the end of a line,
// a dash never starts a line, particles (же, ли, бы) stay with their word, a number stays with its unit.
// Works on text nodes after rendering, so formulas, code and pictures are untouched.
(function () {
  const NB = ' ';
  const SKIP = 'PRE, CODE, KBD, SCRIPT, STYLE, SVG, .katex, .gfx, .gfx-fail, .rawmath, textarea';
  const SHORT = /(^|[\s(«"„“ ])([A-Za-zА-Яа-яЁёІіЇїЄєҐґ]{1,2}|[0-9]{1,3}|№|§)[ \t]+(?=\S)/g;
  // "в <b>доме</b>": the short word ends one text node, the next word is in the following one
  const END = /(^|[\s(«"„“ ])([A-Za-zА-Яа-яЁёІіЇїЄєҐґ]{1,2})[ \t]+$/;
  const DASH =/[ \t]+([—–])(?=\s)/g;
  const PARTICLE = /[ \t]+(же|ли|ль|бы|б|ж)(?=[\s.,!?;:)»]|$)/gi;
  const UNIT = /(\d)[ \t]+(?=(?:[%‰°]|[A-Za-zА-Яа-яЁёІіЇїЄєҐґ]{1,4}\.?)(?:[\s.,;:!?)»]|$))/g;

  function fix(text) {
    // twice: "и в доме" — both short words in a row
    return text.replace(SHORT, '$1$2' + NB).replace(SHORT, '$1$2' + NB).replace(END, '$1$2' + NB)
      .replace(DASH, NB + '$1').replace(PARTICLE, NB + '$1').replace(UNIT, '$1' + NB);
  }

  window.typography = function (root) {
    const walker = document.createTreeWalker(root, NodeFilter.SHOW_TEXT, {
      acceptNode(n) {
        const p = n.parentElement;
        if (!p || !n.nodeValue.trim() || p.closest(SKIP)) return NodeFilter.FILTER_REJECT;
        return NodeFilter.FILTER_ACCEPT;
      },
    });
    const nodes = [];
    while (walker.nextNode()) nodes.push(walker.currentNode);
    nodes.forEach((n) => {
      const v = fix(n.nodeValue);
      if (v !== n.nodeValue) n.nodeValue = v;
    });
  };
})();
