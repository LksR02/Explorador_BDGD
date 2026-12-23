'use strict';
/* The conversation as a page.  Python keeps every decision (bases, AI, map,
   files); this script draws what it receives and reports what the user does.
   Messages in both directions are JSON texts through one small bridge. */

const App = (() => {
  const { make } = Markdown;
  const $ = id => document.getElementById(id);
  const main = $('conversa'), box = $('texto'), sendButton = $('enviar');
  let bridge = null, state = {}, live = null, map = null, follow = true, mapHost = null;

  const post = (action, data = {}) => { if (bridge) bridge.acao(JSON.stringify({ acao: action, ...data })); };
  const button = (text, run, className = 'link') => {
    const node = make('button', className, ...(text instanceof Array ? text : [text]));
    node.type = 'button';
    node.addEventListener('click', event => run(event));
    return node;
  };

  const PATHS = {
    mais: 'M12 5v14M5 12h14', historico: 'M3.5 12a8.5 8.5 0 1 0 2.6-6.1M3 4v4h4M12 7.500V12l3 2', pontos: 'M5 12h.01M12 12h.01M19 12h.01',
    baixo: 'M6 9l6 6 6-6', enviar: 'M12 19V5M5.500 11.500 12 5l6.500 6.500', parar: 'M7 7h10v10H7z', fechar: 'M6 6l12 12M18 6 6 18', certo: 'M5 12.500l4.500 4.500L19 7.500',
    alerta: 'M12 8v5M12 16.500h.01M12 3 2 20.500h20z', mapa: 'M9 4 3 6.500v13.500l6-2.500 6 2.500 6-2.500V4l-6 2.500zM9 4v13.500M15 6.500V20', lupa: 'M10.500 17a6.500 6.500 0 1 0 0-13 6.500 6.500 0 0 0 0 13zM15.500 15.500 20.500 20.500',
    lixo: 'M4.500 7h15M9.500 7V4.500h5V7M6.500 7l1 12.500h9L17.500 7M10 10.500v5.500M14 10.500v5.500', copiar: 'M8.500 8.500h11v11h-11zM15.500 8.500v-4h-11v11h4', esquerda: 'M15 5l-7 7 7 7', direita: 'M9 5l7 7-7 7',
    mira: 'M12 3v4M12 17v4M3 12h4M17 12h4M12 16a4 4 0 1 0 0-8 4 4 0 0 0 0 8z', documento: 'M6 3h8l4.500 4.500V21H6zM14 3v5h4.500',
  };
  const icon = name => {
    const node = document.createElementNS('http://www.w3.org/2000/svg', 'svg'), path = document.createElementNS('http://www.w3.org/2000/svg', 'path');
    node.setAttribute('viewBox', '0 0 24 24');
    node.setAttribute('class', `i i-${name}`);
    node.setAttribute('aria-hidden', 'true');
    path.setAttribute('d', PATHS[name]);
    node.append(path);
    return node;
  };
  const count = (number, one, many) => `${number.toLocaleString('pt-BR')} ${number === 1 ? one : many}`;
  const elapsed = seconds => seconds < 60 ? `${Math.floor(seconds)} s` : `${Math.floor(seconds / 60)} min ${Math.floor(seconds % 60)} s`;

  // -------------------------------------------------------------- floating
  let floating = null;
  function closeFloating() {
    if (!floating) return;
    floating.node.remove();
    floating.anchor.setAttribute('aria-expanded', 'false');
    floating = null;
  }
  function float(anchor, ...content) {
    const same = floating && floating.anchor === anchor;
    closeFloating();
    if (same) return null;
    const node = make('div', 'popover', ...content), place = anchor.getBoundingClientRect();
    document.body.append(node);
    const size = node.getBoundingClientRect();
    node.style.left = `${Math.max(8, Math.min(innerWidth - size.width - 8, place.left))}px`;
    if (place.top > innerHeight / 2) node.style.bottom = `${innerHeight - place.top + 6}px`;
    else node.style.top = `${place.bottom + 6}px`;
    node.style.maxHeight = `${(place.top > innerHeight / 2 ? place.top : innerHeight - place.bottom) - 18}px`;
    anchor.setAttribute('aria-expanded', 'true');
    floating = { node, anchor };
    const first = node.querySelector('[aria-selected="true"], input, button');
    if (first) first.focus({ preventScroll: true });
    return node;
  }
  document.addEventListener('pointerdown', event => {
    if (floating && !floating.node.contains(event.target) && !floating.anchor.contains(event.target)) closeFloating();
  });
  document.addEventListener('keydown', event => {
    if (event.key === 'Escape' && floating) { const { anchor } = floating; closeFloating(); anchor.focus(); return; }
    if (!floating || !['ArrowDown', 'ArrowUp'].includes(event.key)) return;
    const options = [...floating.node.querySelectorAll('button:not(:disabled)')], index = options.indexOf(document.activeElement);
    event.preventDefault();
    options[(index + (event.key === 'ArrowDown' ? 1 : options.length - 1) + options.length) % options.length]?.focus();
  });
  const option = (title, detail, chosen, run) => {
    const node = button([make('span', 'mark', ...(chosen ? [icon('certo')] : [])), make('span', '', make('b', '', title), ...(detail ? [make('small', '', detail)] : []))],
      () => { closeFloating(); run(); }, 'option');
    node.setAttribute('role', 'option');
    node.setAttribute('aria-selected', String(Boolean(chosen)));
    return node;
  };
  function toast(text) {
    const node = make('div', 'toast', text);
    node.setAttribute('role', 'status');
    document.body.append(node);
    setTimeout(() => node.remove(), 1800);
  }

  // ------------------------------------------------------------- scrolling
  let moved = false;
  const distance = () => main.scrollHeight - main.clientHeight - main.scrollTop;
  function keepInView() {
    // Follows the answer, but its beginning never leaves the screen: reading starts at the top.
    if (follow) {
      const wanted = Math.min(main.scrollHeight - main.clientHeight, live && live.writing ? live.text.offsetTop - 14 : Infinity);
      if (wanted > main.scrollTop) { moved = true; main.scrollTop = wanted; }
    }
    $('fim').hidden = distance() < 60;
  }
  main.addEventListener('scroll', () => {
    if (!moved) follow = distance() < 40;
    moved = false;
    $('fim').hidden = distance() < 60;
  }, { passive: true });
  $('fim').append(icon('baixo'));
  $('fim').addEventListener('click', () => { follow = true; main.scrollTo({ top: main.scrollHeight, behavior: 'smooth' }); });
  new ResizeObserver(() => keepInView()).observe(main);

  // --------------------------------------------------------------- answers
  class Answer {
    constructor() {
      this.buffer = '';
      this.steps = new Map();
      this.started = Date.now();
      this.writing = false;
      this.what = make('span', 'what', 'Pensando');
      this.time = make('span', 'time');
      this.status = button([make('span', 'spin'), this.what, this.time, icon('baixo')], () => this.toggle(), 'status');
      this.list = make('ol', 'steps');
      this.list.hidden = true;
      this.text = make('div', 'text');
      this.extras = make('div', 'extras');
      this.node = make('article', 'answer', this.status, this.list, this.text, this.extras);
      this.clock = setInterval(() => this.tick(), 1000);
    }
    toggle(open = this.list.hidden) {
      this.list.hidden = !open;
      this.status.setAttribute('aria-expanded', String(open));
    }
    tick() { this.time.textContent = elapsed((Date.now() - this.started) / 1000); }
    say(text) { if (this.what.textContent !== text) this.what.textContent = text; }
    write(text) {
      this.buffer += text;
      this.writing = true;
      this.say('Escrevendo');
      if (this.frame) return;
      this.frame = requestAnimationFrame(() => { this.frame = 0; Markdown.update(this.text, this.buffer); keepInView(); });
    }
    remark(text) {  // What came before a tool is a comment, not the answer.
      cancelAnimationFrame(this.frame);
      this.frame = 0;
      this.buffer = '';
      this.writing = false;
      Markdown.update(this.text, '');
      if (text) this.step(`nota-${this.steps.size}`, text, 'note');
      this.say('Pensando');
    }
    step(id, text, kind) {
      const known = this.steps.get(id), node = known || make('li');
      node.className = kind;
      node.replaceChildren(make('span', 'dot', ...(kind === 'done' ? [icon('certo')] : kind === 'error' ? [icon('alerta')] : [])), make('span', '', text));
      if (!known) { this.steps.set(id, node); this.list.append(node); }
      if (kind === 'running') this.say(text);
      keepInView();
    }
    stop(summary) {
      clearInterval(this.clock);
      cancelAnimationFrame(this.frame);
      this.node.classList.add('ended');
      const actions = [...this.steps.values()].filter(node => node.className !== 'note').length;
      this.status.hidden = !this.steps.size;
      this.what.textContent = count(actions, 'etapa', 'etapas');
      this.time.textContent = summary || '';
      this.toggle(false);
    }
    finish(data, summary) {
      this.stop(summary);
      this.writing = false;
      Markdown.update(this.text, data.resposta);
      if (!this.extras.childElementCount) (data.graficos || []).forEach((spec, index) => this.chart(spec, { troca: data.numero, grafico: index }));
      for (const [index, file] of (data.arquivos || []).entries()) if (!this.files) this.file(file, { troca: data.numero, arquivo: index });
      this.evidence(data);
    }
    chart(spec, place) { this.extras.append(Charts.card(spec, () => post('salvar_grafico', { ...place, titulo: spec.title }))); keepInView(); }
    file(file, place) {
      this.files = true;
      this.extras.append(make('div', 'file', icon('documento'), make('span', '', file.nome),
        button('Abrir', () => post('abrir_arquivo', { ...place, caminho: file.nome })), button('Editar no QGIS', () => post('editar_layout', { nome: file.layout }))));
      keepInView();
    }
    evidence(data) {
      const line = make('div', 'sources', make('span', data.fontes ? '' : 'warn', data.fontes || 'Resposta sem consulta às bases.'));
      if (data.resultados.length) {
        const fold = make('details', 'evidence', make('summary', '', `Dados e SQL (${data.resultados.length})`));
        fold.addEventListener('toggle', () => {
          if (fold.open && fold.childElementCount === 1) data.resultados.forEach((result, index) => fold.append(resultView(result, { troca: data.numero, resultado: index })));
        });
        this.node.append(fold);
      }
      const copy = button([icon('copiar'), 'Copiar'], () => { post('copiar', { troca: data.numero }); toast('Resposta copiada'); }, 'link small');
      this.node.append(make('div', 'foot', line, copy));
    }
    fail(data) {
      this.stop();
      this.writing = false;
      const notice = make('div', `notice ${data.tom}`, ...(data.titulo ? [make('strong', '', data.titulo)] : []), make('p', '', data.texto));
      if (data.acoes.length) notice.append(make('div', 'actions', ...data.acoes.map(({ texto, acao }, index) => button(texto, () => post(acao, { texto: data.pergunta }), index ? 'plain' : 'primary'))));
      this.node.append(notice);
      keepInView();
    }
  }

  function resultView(result, place) {
    const head = make('tr', '', ...result.colunas.map((name, index) => { const cell = make('th', '', name); if (result.numericas[index]) cell.className = 'n'; return cell; }));
    const rows = result.amostra.map(row => make('tr', '', ...row.map((value, index) => { const cell = make('td', result.numericas[index] ? 'n' : '', value); cell.title = value; return cell; })));
    const code = make('pre', '', make('code', '', result.sql));
    const parts = [make('strong', '', result.objetivo), make('div', 'meta', result.resumo)];
    if (rows.length) parts.push(make('div', 'grid', make('table', '', make('thead', '', head), make('tbody', '', ...rows))));
    return make('section', 'result', ...parts, code, make('div', 'actions',
      button('Copiar SQL', () => { post('copiar_sql', place); toast('SQL copiado'); }), button('Abrir tabela', () => post('tabela', place)), button('Exportar CSV', () => post('csv', place))));
  }

  // ------------------------------------------------------------------- map
  const picture = item => {
    const node = make('img');
    node.src = item.imagem;
    node.width = item.largura;
    node.height = item.altura;
    node.alt = '';
    return node;
  };
  const opened = new Set();
  function drawMap() {
    if (!mapHost) return;
    if (!map || !map.camadas.length && !map.cenas.length) { mapHost.hidden = true; return; }
    mapHost.hidden = false;
    const parts = [make('div', 'map-head', icon('mapa'), make('div', '', make('strong', '', map.titulo), ...(map.subtitulo ? [make('small', '', map.subtitulo)] : [])))];
    if (map.cenas.length) {
      const now = map.cena, scene = map.cenas[now];
      const back = button([icon('esquerda')], () => post('cena', { numero: now - 1 }), 'icon'), next = button([icon('direita')], () => post('cena', { numero: now + 1 }), 'icon');
      back.disabled = now < 0;
      next.disabled = now >= map.cenas.length - 1;
      back.title = back.ariaLabel = 'Cena anterior';
      next.title = next.ariaLabel = 'Próxima cena';
      const dots = make('div', 'dots', ...[-1, ...map.cenas.keys()].map(index => {
        const dot = button('', () => post('cena', { numero: index }), index === now ? 'on' : '');
        dot.title = dot.ariaLabel = index < 0 ? 'Mapa completo' : `${index + 1}. ${map.cenas[index].titulo}`;
        return dot;
      }));
      parts.push(make('div', 'scenes', back, make('div', 'scene', make('small', '', now < 0 ? `Roteiro em ${map.cenas.length} cenas` : `Cena ${now + 1} de ${map.cenas.length}`),
        make('strong', '', scene ? scene.titulo : 'Mapa completo'), make('p', '', scene ? scene.texto : 'Avance para ver uma parte de cada vez.'), dots), next));
    }
    const layers = make('div', 'layers');
    for (const layer of map.camadas) {
      const toggle = make('input'), single = layer.itens.length === 1 && !layer.itens[0].rotulo && !layer.tamanhos.length;
      toggle.type = 'checkbox';
      toggle.checked = layer.visivel;
      toggle.addEventListener('change', () => post('camada', { id: layer.id, visivel: toggle.checked }));
      const label = make('label', '', toggle, make('i', 'switch'), make('span', '', layer.nome)), row = make('div', 'layer', label);
      if (single) row.append(picture(layer.itens[0]));
      else {
        const more = button([icon('baixo')], () => { opened.has(layer.id) ? opened.delete(layer.id) : opened.add(layer.id); drawMap(); }, 'icon tiny');
        more.title = more.ariaLabel = `Legenda de ${layer.nome}`;
        more.setAttribute('aria-expanded', String(opened.has(layer.id)));
        row.append(more);
      }
      const near = button([icon('mira')], () => post('aproximar', { id: layer.id }), 'icon tiny');
      near.title = near.ariaLabel = `Aproximar ${layer.nome}`;
      row.append(near);
      layers.append(row);
      if (!single && opened.has(layer.id)) {
        const legend = make('div', 'legend', ...layer.itens.filter(item => item.rotulo).map(item => make('div', '', picture(item), make('span', '', item.rotulo))));
        if (layer.tamanhos.length) legend.append(make('small', '', layer.titulo_tamanhos), make('div', 'sizes', ...layer.tamanhos.flatMap(item => [picture(item), make('span', '', item.rotulo)])));
        layers.append(legend);
      }
    }
    parts.push(layers);
    const save = button('Exportar', event => {
      const tour = map.cenas.length, choices = [option('PDF', 'Título, mapa, legenda, escala e fontes', false, () => post('exportar', { formato: 'pdf' })), option('Imagem PNG', 'O mesmo layout, para slides e relatórios', false, () => post('exportar', { formato: 'png' }))];
      if (tour) choices.unshift(option('PDF do roteiro', `${tour} páginas, uma para cada cena`, false, () => post('exportar', { formato: 'pdf', roteiro: true })));
      float(event.currentTarget, ...choices);
    }, 'plain');
    parts.push(make('div', 'actions', button(map.legenda ? 'Tirar legenda do mapa' : 'Mostrar legenda no mapa', () => post('legenda', { mostrar: !map.legenda }), 'plain'), save));
    mapHost.replaceChildren(...parts);
    keepInView();
  }
  function hostMap(answer) {  // The card lives in the latest answer that touched the map.
    if (mapHost && answer.node.contains(mapHost)) return;
    if (mapHost) mapHost.remove();
    mapHost = make('section', 'map');
    answer.extras.prepend(mapHost);
    drawMap();
  }

  // ---------------------------------------------------------- conversation
  const ask = text => main.append(make('div', 'question', text));
  function conversation(exchanges) {
    if (live) { live.stop(); live = null; }
    mapHost = null;
    main.replaceChildren();
    let mapped = null;
    for (const exchange of exchanges) {
      ask(exchange.pergunta);
      const answer = new Answer();
      main.append(answer.node);
      answer.finish(exchange);
      if (exchange.mapa) mapped = answer;
    }
    if (mapped) hostMap(mapped);
    if (!exchanges.length) welcome();
    follow = true;
    requestAnimationFrame(() => { moved = true; main.scrollTop = main.scrollHeight; $('fim').hidden = true; });
  }
  function welcome() {
    if (!state.passos) return;
    const page = make('div', 'welcome', make('h1', '', 'Pergunte às bases da ANEEL'),
      make('p', '', 'Escreva em português, sem SQL. As respostas usam somente as suas BDGDs, todas ao mesmo tempo, e mostram de onde veio cada número.'));
    for (const { titulo, texto, botao, acao } of state.passos) {
      const card = make('div', 'notice info', make('strong', '', titulo), make('p', '', texto));
      if (botao) card.append(make('div', 'actions', button(botao, () => post(acao), 'primary')));
      page.append(card);
    }
    if (state.sugestoes.length) {
      page.append(make('small', '', 'Para começar:'));
      for (const { texto, mapa } of state.sugestoes) page.append(button([icon(mapa ? 'mapa' : 'lupa'), make('span', '', texto)], () => submit(texto), 'suggestion'));
    }
    main.replaceChildren(page);
  }

  // -------------------------------------------------------------- composer
  function fit() {
    box.style.height = 'auto';
    box.style.height = `${Math.min(168, box.scrollHeight)}px`;
    sendButton.disabled = !state.trabalhando && !box.value.trim();
  }
  function submit(text) {
    if (!text.trim() || state.trabalhando) return;
    post('perguntar', { texto: text.trim() });
  }
  $('caixa').addEventListener('submit', event => {
    event.preventDefault();
    if (state.trabalhando) { sendButton.disabled = true; post('parar'); } else submit(box.value);
  });
  box.addEventListener('input', fit);
  box.addEventListener('keydown', event => {
    if (event.key === 'Enter' && !event.shiftKey && !event.isComposing) { event.preventDefault(); if (!state.trabalhando) submit(box.value); }
  });

  // ----------------------------------------------------------------- state
  function show(next) {
    const before = state;
    state = next;
    for (const [id, item] of [['bases', state.bases], ['ia', state.ia]]) {
      $(id).textContent = item.texto;
      $(id).title = item.dica;
      $(id).classList.toggle('pending', item.pendente);
    }
    box.placeholder = state.pronto ? 'Pergunte ou peça um mapa…' : 'Baixe uma base e conecte a IA para começar';
    $('modos').replaceChildren(...state.modos.map(({ id, nome, dica }) => {
      const node = button(nome, () => post('modo', { valor: id }), id === state.modo ? 'on' : '');
      node.title = dica;
      node.setAttribute('role', 'radio');
      node.setAttribute('aria-checked', String(id === state.modo));
      return node;
    }));
    const effort = $('esforco'), chosen = state.esforcos.find(item => item.id === state.esforco);
    effort.hidden = !state.esforcos.length;
    effort.replaceChildren(make('span', 'bars', ...state.esforcos.map((_, index) => make('i', index <= state.esforcos.indexOf(chosen) ? 'on' : ''))),
      make('span', '', `Esforço: ${chosen ? chosen.nome : 'padrão'}`), icon('baixo'));
    effort.title = 'Quanto a IA pensa antes de responder. Vale já para a próxima etapa.';
    $('aviso').replaceChildren(...(state.plano ? ['Usando o plano ChatGPT. ', button('Gerenciar uso', () => post('uso')), ' · '] : []), state.aviso);
    sendButton.replaceChildren(icon(state.trabalhando ? 'parar' : 'enviar'));
    sendButton.title = sendButton.ariaLabel = state.trabalhando ? 'Parar' : 'Enviar (Enter; Shift+Enter quebra a linha)';
    sendButton.classList.toggle('stop', state.trabalhando);
    fit();
    if (main.querySelector('.welcome') || !main.childElementCount && !live) welcome();
    if (before.trabalhando && !state.trabalhando && document.hasFocus()) box.focus({ preventScroll: true });
  }
  $('esforco').addEventListener('click', event => {
    const items = state.esforcos.map(item => option(item.nome + (item.id === state.esforco_padrao ? ' (padrão do modelo)' : ''), item.dica, item.id === state.esforco, () => post('esforco', { valor: item.id })));
    float(event.currentTarget, make('div', 'title', 'Nível de esforço'), ...items);
  });
  $('bases').addEventListener('click', event => {
    if (state.bases.pendente) { post('bases'); return; }
    const groups = state.bases.grupos.map(({ nome, anos, fonte }) => make('div', 'group', make('b', '', nome), make('span', '', anos.join(', ')), make('small', '', fonte)));
    const warnings = state.bases.avisos.map(text => make('p', 'warn', text));
    float(event.currentTarget, make('div', 'title', 'A IA consulta todas estas bases'), ...groups, ...warnings, button('Abrir catálogo de bases', () => { closeFloating(); post('bases'); }, 'plain wide'));
  });
  let models = null;
  $('ia').addEventListener('click', event => {
    if (state.ia.pendente) { post('conectar'); return; }
    models = make('div', 'models', make('p', 'muted', 'Carregando modelos…'));
    float(event.currentTarget, make('div', 'title', state.ia.servico), models, button('Conta e outras IAs…', () => { closeFloating(); post('conectar'); }, 'plain wide'));
    post('modelos');
  });
  $('nova').append(icon('mais'));
  $('nova').addEventListener('click', () => { post('nova'); box.focus(); });
  $('historico').append(icon('historico'));
  $('historico').addEventListener('click', () => post('historico'));
  $('menu').append(icon('pontos'));
  $('menu').addEventListener('click', event => {
    float(event.currentTarget, option('Catálogo de bases', '', false, () => post('bases')), option('Conectar IA', '', false, () => post('conectar')),
      option('Usar em outra IA (MCP)', '', false, () => post('mcp')), option('Excluir esta conversa', '', false, () => post('excluir')));
  });
  function past(items) {
    const find = make('input'), list = make('div', 'past');
    find.type = 'search';
    find.placeholder = 'Buscar conversa';
    const fill = () => {
      const wanted = find.value.trim().toLowerCase(), found = items.filter(item => item.titulo.toLowerCase().includes(wanted));
      list.replaceChildren(...found.map(item => {
        const row = make('div', `row${item.atual ? ' on' : ''}`, button([make('b', '', item.titulo), make('small', '', item.quando)], () => { closeFloating(); post('abrir', { id: item.id }); }, 'open'));
        const erase = button([icon('lixo')], () => { closeFloating(); post('excluir', { id: item.id }); }, 'icon tiny');
        erase.title = erase.ariaLabel = 'Excluir conversa';
        row.append(erase);
        return row;
      }));
      if (!found.length) list.append(make('p', 'muted', items.length ? 'Nenhuma conversa encontrada.' : 'As conversas ficam guardadas aqui, neste computador.'));
    };
    find.addEventListener('input', fill);
    fill();
    float($('historico'), make('div', 'title', 'Conversas anteriores'), ...(items.length > 6 ? [find] : []), list);
  }

  // ---------------------------------------------------------------- events
  const handlers = {
    estado: show,
    conversa: ({ trocas }) => conversation(trocas),
    pergunta({ texto }) {
      if (main.querySelector('.welcome')) main.replaceChildren();
      box.value = '';
      ask(texto);
      live = new Answer();
      main.append(live.node);
      follow = true;
      fit();
      moved = true;
      main.scrollTop = main.scrollHeight;
    },
    refazer() {  // The failed attempt gives place to the new one.
      if (main.lastElementChild) main.lastElementChild.remove();
      if (main.lastElementChild) main.lastElementChild.remove();
    },
    texto: ({ texto }) => live && live.write(texto),
    observacao: ({ texto }) => live && live.remark(texto),
    etapa: ({ id, texto, estado }) => live && live.step(id, texto, estado),
    grafico: ({ grafico, lugar }) => live && live.chart(grafico, lugar),
    arquivo: ({ arquivo }) => live && live.file(arquivo, {}),
    mapeou: () => live && hostMap(live),
    resposta({ troca, resumo }) { if (live) { const answer = live; live.finish(troca, resumo); live = null; if (troca.mapa) hostMap(answer); keepInView(); } },
    falha(data) { if (live) { live.fail(data); live = null; } },
    mapa({ mapa }) { map = mapa; drawMap(); },
    preparo({ texto, percentual }) {
      const area = $('preparo'), bar = area.querySelector('progress');
      area.hidden = texto === null;
      if (texto === null) return;
      area.querySelector('span').textContent = texto;
      if (percentual < 0) bar.removeAttribute('value'); else bar.value = percentual;
    },
    modelos({ lista, erro }) {
      if (!models || !models.isConnected) return;
      const find = make('input'), list = make('div', 'list');
      find.type = 'search';
      find.placeholder = 'Buscar modelo';
      const fill = () => list.replaceChildren(...lista.filter(item => item.nome.toLowerCase().includes(find.value.trim().toLowerCase())).slice(0, 60)
        .map(item => option(item.nome, '', item.atual, () => post('modelo', { id: item.id }))));
      find.addEventListener('input', fill);
      if (erro) models.replaceChildren(make('p', 'warn', erro));
      else { fill(); models.replaceChildren(...(lista.length > 9 ? [find] : []), list); }
    },
    historico: ({ conversas }) => past(conversas),
    aviso: ({ texto }) => toast(texto),
  };
  $('preparo').querySelector('button').addEventListener('click', () => post('cancelar_preparo'));
  Markdown.onLink = address => post('link', { endereco: address });

  function receive(text) {
    const message = JSON.parse(text), handler = handlers[message.tipo];
    if (handler) handler(message);
  }
  function connect(object) {
    bridge = object;
    bridge.evento.connect(receive);
    post('pronto');
  }
  return { connect, receive };
})();

new QWebChannel(qt.webChannelTransport, channel => App.connect(channel.objects.ponte));
