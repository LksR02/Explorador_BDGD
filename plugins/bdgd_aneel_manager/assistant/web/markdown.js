'use strict';
/* Markdown written by the model, turned into page elements.

   Text only ever enters the page through text nodes, never as HTML, so an
   answer cannot run code or load anything.  While an answer arrives, only the
   blocks that changed are drawn again. */

if (!Element.prototype.replaceChildren) {  // The engine of Qt 5 is older.
  Element.prototype.replaceChildren = function replaceChildren(...nodes) { this.textContent = ''; this.append(...nodes); };
}

const Markdown = (() => {
  const make = (tag, className, ...children) => {
    const node = document.createElement(tag);
    if (className) node.className = className;
    node.append(...children);
    return node;
  };

  // ---------------------------------------------------------------- inline
  const INLINE = new RegExp([
    '\\\\([\\\\`*_{}\\[\\]()#+\\-.!|~>])',                          // 1 escaped character
    '(`+)([\\s\\S]*?[^`])\\2(?!`)',                                  // 2, 3 code
    '\\[([^\\]]+)\\]\\((https?://[^\\s)]+)\\)',                      // 4, 5 link
    '(\\*\\*|__)(?=\\S)([\\s\\S]*?\\S)\\6',                          // 6, 7 strong
    '([*_])(?=[^\\s*_])([\\s\\S]*?[^\\s*_])\\8(?![\\w*])',           // 8, 9 emphasis
    '~~(?=\\S)([\\s\\S]*?\\S)~~',                                    // 10 struck
    '(https?://[^\\s<>()]+[^\\s<>().,;:!?])',                        // 11 bare address
  ].join('|'));

  const link = (text, address) => {
    const node = make('a', '', ...(text instanceof Array ? text : [text]));
    node.href = '#';
    node.title = address;
    node.addEventListener('click', event => { event.preventDefault(); Markdown.onLink(address); });
    return node;
  };

  function inline(text) {
    const nodes = [];
    let rest = text, before = '';
    while (rest) {
      const found = INLINE.exec(rest);
      if (!found) break;
      const previous = found.index ? rest[found.index - 1] : before;
      const marker = found[8] || found[6];
      if (marker && marker[0] === '_' && /\w/.test(previous || '')) {  // Names such as ene_01_kwh.
        const skip = found.index + marker.length;
        nodes.push(rest.slice(0, skip));
        before = '_';
        rest = rest.slice(skip);
        continue;
      }
      if (found.index) nodes.push(rest.slice(0, found.index));
      if (found[1]) nodes.push(found[1]);
      else if (found[2]) nodes.push(make('code', '', found[3].trim()));
      else if (found[5]) nodes.push(link(inline(found[4]), found[5]));
      else if (found[6]) nodes.push(make('strong', '', ...inline(found[7])));
      else if (found[8]) nodes.push(make('em', '', ...inline(found[9])));
      else if (found[10]) nodes.push(make('s', '', ...inline(found[10])));
      else nodes.push(link(found[11], found[11]));
      before = found[0].slice(-1);
      rest = rest.slice(found.index + found[0].length);
    }
    if (rest) nodes.push(rest);
    return nodes;
  }

  const lines = text => {
    const nodes = [];
    text.split('\n').forEach((line, index) => {
      if (index) nodes.push(document.createElement('br'));
      nodes.push(...inline(line.trim()));
    });
    return nodes;
  };

  // ---------------------------------------------------------------- blocks
  const FENCE = /^\s{0,3}(```+|~~~+)\s*([\w-]*)/, ITEM = /^(\s*)([-*+•]|\d{1,3}[.)])\s+(.*)$/;
  const RULE = /^\s{0,3}([-*_])(\s*\1){2,}\s*$/, HEADING = /^\s{0,3}(#{1,6})\s+(.*?)\s*#*\s*$/, DIVIDER = /^\s*\|?\s*:?-{2,}:?\s*(\|\s*:?-{2,}:?\s*)*\|?\s*$/;

  /* Pieces that can be drawn independently of each other. */
  function split(text) {
    const blocks = [], source = text.replace(/\r/g, '').split('\n');
    let current = [], fence = '';
    const close = () => { if (current.length) blocks.push(current.join('\n')); current = []; };
    for (const line of source) {
      if (fence) {
        current.push(line);
        if (line.trim().startsWith(fence)) { fence = ''; close(); }
        continue;
      }
      const opening = FENCE.exec(line);
      if (opening) { close(); fence = opening[1]; current.push(line); continue; }
      if (!line.trim()) {
        if (current.length && ITEM.test(current[0])) current.push(line);  // A list may continue after an empty line.
        else close();
        continue;
      }
      if (HEADING.test(line) || RULE.test(line)) { close(); blocks.push(line); continue; }
      const inList = current.length && ITEM.test(current[0]);
      if (inList && current[current.length - 1] === '' && !ITEM.test(line) && !/^\s/.test(line)) close();
      if (!inList && current.length && ITEM.test(line)) close();
      if (!inList && line.trim().startsWith('|') && current.length && !current[0].trim().startsWith('|')) close();
      current.push(line);
    }
    close();
    return blocks;
  }

  function list(source) {
    const items = [];
    for (const line of source) {
      const found = ITEM.exec(line);
      if (found) items.push({ level: found[1].replace(/\t/g, '    ').length, ordered: /\d/.test(found[2]), start: parseInt(found[2], 10), text: [found[3]] });
      else if (line.trim() && items.length) items[items.length - 1].text.push(line);
    }
    const build = position => {
      const { level, ordered, start } = items[position];
      const node = make(ordered ? 'ol' : 'ul');
      if (ordered && start > 1) node.start = start;
      while (position < items.length && items[position].level >= level) {
        const item = items[position], entry = make('li'), task = /^\[([ xX])\]\s+/.exec(item.text[0]);
        if (task) {
          entry.className = 'task';
          entry.append(task[1] === ' ' ? '☐ ' : '☑ ');
          item.text[0] = item.text[0].slice(task[0].length);
        }
        entry.append(...lines(item.text.join('\n')));
        node.append(entry);
        position += 1;
        if (position < items.length && items[position].level > level + 1) {
          const [inner, next] = build(position);
          entry.append(inner);
          position = next;
        } else if (position < items.length && items[position].level === level && items[position].ordered !== ordered) break;
      }
      return [node, position];
    };
    const holder = document.createDocumentFragment();
    for (let position = 0; position < items.length;) {
      const [node, next] = build(position);
      holder.append(node);
      position = next;
    }
    return holder;
  }

  const cells = line => line.trim().replace(/^\||\|$/g, '').split(/(?<!\\)\|/).map(cell => cell.trim());

  function table(source) {
    const sides = cells(source[1]).map(cell => cell.endsWith(':') ? (cell.startsWith(':') ? 'center' : 'right') : '');
    const row = (line, tag) => make('tr', '', ...cells(line).map((cell, index) => {
      const node = make(tag, '', ...inline(cell));
      if (sides[index]) node.style.textAlign = sides[index];
      return node;
    }));
    const body = source.slice(2).filter(line => line.trim()).map(line => row(line, 'td'));
    return make('div', 'table', make('table', '', make('thead', '', row(source[0], 'th')), make('tbody', '', ...body)));
  }

  function block(text) {
    const source = text.split('\n'), first = source[0], fence = FENCE.exec(first);
    if (fence) {
      const closed = source.length > 1 && source[source.length - 1].trim().startsWith(fence[1]);
      return make('pre', '', make('code', '', source.slice(1, closed ? -1 : undefined).join('\n')));
    }
    const heading = HEADING.exec(first);
    if (heading && source.length === 1) return make(`h${Math.min(4, heading[1].length + 1)}`, '', ...inline(heading[2]));
    if (RULE.test(first) && source.length === 1) return make('hr');
    if (ITEM.test(first)) return list(source);
    if (first.includes('|') && source.length > 1 && DIVIDER.test(source[1])) return table(source);
    if (/^\s{0,3}>/.test(first)) return make('blockquote', '', ...lines(source.map(line => line.replace(/^\s{0,3}>\s?/, '')).join('\n')));
    return make('p', '', ...lines(text));
  }

  /* Keeps a container equal to ``text``, touching only what changed. */
  function update(container, text) {
    const known = container.blocks || (container.blocks = []), wanted = split(text);
    wanted.forEach((source, index) => {
      if (known[index] === source) return;
      const holder = make('div', 'block', block(source));
      if (index < container.children.length) container.children[index].replaceWith(holder);
      else container.append(holder);
      known[index] = source;
    });
    while (container.children.length > wanted.length) container.lastChild.remove();
    known.length = wanted.length;
  }

  return { update, make, onLink: () => {} };
})();
