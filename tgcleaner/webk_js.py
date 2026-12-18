"""JavaScript-библиотека, которая внедряется на страницу Telegram Web K (window.__tcw).

Строки чатов определяются по атрибуту data-peer-id (Web K: у людей и ботов положительный, у групп и каналов
отрицательный). Тип диалога берётся из внутреннего кэша Web K (window.apiManagerProxy.getPeer), если он доступен.
Здесь нет ни одного клика: библиотека только читает страницу, прокручивает список и рисует LIVE-подсветку.

v7 (Telegram Cleaner 5.2): подписи пунктов меню читаются без глифов иконочного шрифта tgico (они лежат в тексте элемента
и ломали сопоставление «<глиф>Leave Group»), меню описывается полностью (атрибуты, роль, иконка, контейнер), добавлены
состояние открытого чата, поиск кнопки меню в шапке чата и компактный дамп меню для диагностики.
"""

LIB_VERSION = 7  # должен совпадать с const V в JS

JS_LIB = r"""
(() => {
const V = 7;
if (window.__tcw && window.__tcw.v === V) return true;

const SKIP = '#search-container, .sidebar-search, .popup, .btn-menu, #__tc_root';
const norm = s => (s || '').replace(/\s+/g, ' ').trim();

// Глифы иконочного шрифта (область Private Use, в т.ч. дополнительные плоскости) и невидимые символы
const ICON_RX = /[\u{E000}-\u{F8FF}\u{F0000}-\u{FFFFD}\u{100000}-\u{10FFFD}\u200B-\u200F\u202A-\u202E\u2060-\u2064\u2066-\u2069\uFE00-\uFE0F\uFEFF\uFFFC]/gu;
const hex4 = ch => ch.codePointAt(0).toString(16).toUpperCase().padStart(4, '0');
const markIcons = str => String(str || '').replace(ICON_RX, ch => '{U+' + hex4(ch) + '}');
const glyphsOf = str => [...String(str || '')].filter(ch => { ICON_RX.lastIndex = 0; return ICON_RX.test(ch) && ch.codePointAt(0) >= 0xE000; }).map(hex4);
const isIconEl = n => n.nodeType === 1 && (/^svg$/i.test(n.tagName) || n.classList.contains('tgico') ||
  /(^|\s)(btn-menu-item-icon|menu-item-icon|btn-menu-item-icon-right|checkbox-box|icon)(\s|$)/.test(n.getAttribute('class') || ''));
// Подпись пункта меню: без элементов-иконок и без глифов, пробелы схлопнуты
function labelOf(el) {
  if (!el) return '';
  let out = '';
  const walk = n => {
    if (n.nodeType === 3) { out += n.nodeValue; return; }
    if (n.nodeType !== 1) return;
    const t = n.tagName;
    if (t === 'SCRIPT' || t === 'STYLE') return;
    if (n !== el && isIconEl(n)) return;
    if (t === 'IMG') { out += n.getAttribute('alt') || ''; return; }
    for (const c of n.childNodes) walk(c);
  };
  walk(el);
  return norm(out.replace(ICON_RX, ' '));
}

function textOf(el) {
  if (!el) return '';
  let out = '';
  const walk = n => {
    if (n.nodeType === 3) { out += n.nodeValue; return; }
    if (n.nodeType !== 1) return;
    const t = n.tagName;
    if (t === 'SCRIPT' || t === 'STYLE') return;
    if (t === 'IMG') { out += n.getAttribute('alt') || ''; return; }
    for (const c of n.childNodes) walk(c);
  };
  walk(el);
  return norm(out);
}
const R = b => ({x: b.left, y: b.top, w: b.width, h: b.height});
function vis(el) {
  if (!el || !el.isConnected) return false;
  const b = el.getBoundingClientRect();
  if (b.width <= 0 || b.height <= 0) return false;
  const st = getComputedStyle(el);
  return st.display !== 'none' && st.visibility !== 'hidden' && parseFloat(st.opacity || '1') > 0.05;
}
function myId() { try { const v = window.rootScope && window.rootScope.myId; return v ? Number(v) : null; } catch (e) { return null; } }

function peerInfo(pid) {
  try {
    const api = window.apiManagerProxy;
    if (!api || !api.getPeer) return null;
    const p = api.getPeer(Number(pid));
    if (!p) return null;
    const f = p.pFlags || {};
    let un = p.username || '';
    if (!un && p.usernames && p.usernames.length) un = (p.usernames[0] && p.usernames[0].username) || '';
    const nm = [p.first_name, p.last_name].filter(Boolean).join(' ') || p.title || '';
    return {t: p._ || '', bot: !!f.bot, deleted: !!f.deleted, broadcast: !!f.broadcast, megagroup: !!f.megagroup,
            creator: !!f.creator, forum: !!f.forum, monoforum: !!f.monoforum, username: un, name: nm};
  } catch (e) { return null; }
}

function scrollerOf(el) {
  let p = el.parentElement;
  while (p && p !== document.documentElement) {
    const st = getComputedStyle(p);
    if (/(auto|scroll|overlay)/.test(st.overflowY) || p.classList.contains('scrollable')) return p;
    p = p.parentElement;
  }
  return null;
}

// Какой список сейчас на экране: основной или архив (вкладка #chats-archived-container поверх основного)
function listRoot() {
  const arch = document.getElementById('chats-archived-container');
  const main = document.getElementById('chatlist-container');
  if (arch && vis(arch)) {
    const col = document.getElementById('column-left');
    if (col) {
      const r = col.getBoundingClientRect();
      const e = document.elementFromPoint(r.left + Math.min(r.width / 2, 200), r.top + Math.min(r.height * 0.5, 400));
      if (e && arch.contains(e)) return {kind: 'archive', el: arch};
    } else return {kind: 'archive', el: arch};
  }
  return main ? {kind: 'main', el: main} : null;
}

function rowsIn(root) {
  const bad = root.kind === 'main' ? SKIP + ', #chats-archived-container' : SKIP;
  return [...root.el.querySelectorAll('.chatlist-chat[data-peer-id]')].filter(r =>
    !r.closest(bad) && !r.hasAttribute('data-thread-id') && !r.hasAttribute('data-monoforum-parent-peer-id'));
}

function activeScroller(root) {
  const rows = rowsIn(root);
  const set = new Set();
  rows.forEach(r => { const s = scrollerOf(r); if (s) set.add(s); });
  const list = [...set];
  if (!list.length) {
    const s = root.el.querySelector('.scrollable');
    return s ? {sc: s, rows: []} : null;
  }
  let best = list[0];
  if (list.length > 1) {
    for (const s of list) {
      const b = s.getBoundingClientRect();
      const e = document.elementFromPoint(b.left + b.width / 2, b.top + Math.min(b.height / 2, 300));
      if (e && s.contains(e)) { best = s; break; }
    }
  }
  return {sc: best, rows: rows.filter(r => best.contains(r))};
}

const q1 = (el, sel) => el.querySelector(sel);
function titleOf(r) {
  return textOf(q1(r, '.peer-title') || q1(r, '.user-title') || q1(r, '.dialog-title')) || textOf(r).slice(0, 80);
}
function previewOf(r) {
  return textOf(q1(r, '.user-last-message') || q1(r, '.dialog-subtitle'));
}

function rowInfo(r, sr, withTypes) {
  const b = r.getBoundingClientRect();
  const cy = b.top + b.height / 2, cx = b.left + Math.min(b.width * 0.5, 140);
  const inView = !!sr && b.height > 0 && b.width > 0 && cy > sr.top + 2 && cy < sr.bottom - 2;
  let hit = false;
  if (inView) { const e = document.elementFromPoint(cx, cy); hit = !!e && r.contains(e); }
  const pid = r.getAttribute('data-peer-id');
  return {
    pid: pid, title: titleOf(r), preview: previewOf(r), time: textOf(q1(r, '.message-time')),
    pinned: r.classList.contains('is-pinned'), muted: r.classList.contains('is-muted'),
    rect: R(b), pt: {x: cx, y: cy}, inView: inView, hit: hit, menuOpen: r.classList.contains('menu-open'),
    info: withTypes ? peerInfo(pid) : null
  };
}

function pageState() {
  const pc = document.getElementById('page-chats');
  const au = document.getElementById('auth-pages');
  const chats = !!pc && getComputedStyle(pc).display !== 'none' && pc.getBoundingClientRect().width > 0;
  const root = listRoot();
  const se = document.getElementById('search-container');
  const me = myId(), mi = me ? peerInfo(me) : null;
  return {chats: chats, auth: !chats && !!au && vis(au), left: !!document.getElementById('column-left'),
          rows: root ? rowsIn(root).length : 0, mode: root ? root.kind : null, me: me, meName: mi ? mi.name : '',
          internals: !!(window.apiManagerProxy && window.apiManagerProxy.getPeer),
          search: !!se && vis(se) && se.classList.contains('active'), url: location.href};
}

function snapshot(o) {
  o = o || {};
  const root = listRoot();
  if (!root) return {ok: false, mode: null, rows: [], sc: null, archiveRow: null, search: false, me: myId()};
  const act = activeScroller(root);
  const sc = act && act.sc ? act.sc : null;
  const sr = sc ? sc.getBoundingClientRect() : null;
  const out = {ok: true, mode: root.kind, rows: [], sc: null, archiveRow: null, me: myId(), search: pageState().search};
  if (sc) {
    const max = Math.max(0, sc.scrollHeight - sc.clientHeight);
    out.sc = {top: sc.scrollTop, sh: sc.scrollHeight, ch: sc.clientHeight, max: max,
              atTop: sc.scrollTop <= 1, atBottom: sc.scrollTop >= max - 1, rect: R(sr)};
  }
  for (const r of (act ? act.rows : [])) {
    if (o.visible && sr) {  // только строки, центр которых виден в прокручиваемой области
      const b = r.getBoundingClientRect(), cy = b.top + b.height / 2;
      if (!(cy > sr.top + 2 && cy < sr.bottom - 2)) continue;
    }
    out.rows.push(rowInfo(r, sr, !!o.types));
  }
  if (root.kind === 'main') {
    let a = root.el.querySelector('archive-dialog');
    if (!a) for (const r of root.el.querySelectorAll('.chatlist-chat:not([data-peer-id])'))
      if (!r.closest(SKIP) && /archived chats|архив/i.test(textOf(r))) { a = r; break; }
    if (a && !a.closest(SKIP) && vis(a)) {
      const b = a.getBoundingClientRect();
      const cy = b.top + b.height / 2;
      out.archiveRow = {rect: R(b), pt: {x: b.left + Math.min(b.width * 0.5, 140), y: cy}, text: textOf(a),
                        inView: !!sr && cy > sr.top + 2 && cy < sr.bottom - 2};
    }
  }
  return out;
}

function locate(o) {
  const pid = String(o.pid);
  const root = listRoot();
  if (!root) return {count: 0, mode: null};
  const act = activeScroller(root);
  const rows = (act ? act.rows : []).filter(r => r.getAttribute('data-peer-id') === pid);
  if (rows.length !== 1) return {count: rows.length, mode: root.kind};
  const sr = act.sc ? act.sc.getBoundingClientRect() : null;
  const info = rowInfo(rows[0], sr, false);
  info.count = 1; info.mode = root.kind;
  return info;
}

function peerPresence(o) {
  const pid = String(o.pid);
  const root = o.list === 'archive'
    ? document.getElementById('chats-archived-container')
    : document.getElementById('chatlist-container');
  if (!root) return {ready: false, count: null, reason: 'source list container missing'};
  if (!vis(root)) return {ready: false, count: null, reason: 'source list container is not visible'};
  const rows = [...root.querySelectorAll('.chatlist-chat[data-peer-id]')].filter(r =>
    r.getAttribute('data-peer-id') === pid && !r.closest(SKIP) &&
    !r.hasAttribute('data-thread-id') && !r.hasAttribute('data-monoforum-parent-peer-id'));
  return {ready: true, count: rows.length, list: o.list};
}

function scrollList(o) {
  const root = listRoot();
  const act = root && activeScroller(root);
  if (!act || !act.sc) return {ok: false};
  const s = act.sc, before = s.scrollTop, max = Math.max(0, s.scrollHeight - s.clientHeight);
  let t = before;
  if (o.to === 'top') t = 0; else if (o.to === 'bottom') t = max;
  else if (typeof o.to === 'number') t = o.to; else if (typeof o.by === 'number') t = before + o.by;
  t = Math.max(0, Math.min(max, t));
  s.scrollTop = t;
  return {ok: true, before: before, after: s.scrollTop, max: max, sh: s.scrollHeight,
          atTop: s.scrollTop <= 1, atBottom: s.scrollTop >= max - 1};
}

function targets() {
  return [...document.querySelectorAll('.chatlist-chat.menu-open')].map(e =>
    e.getAttribute('data-peer-id') || (e.tagName.toLowerCase() === 'archive-dialog' ? 'archive' : ''));
}
const ITEM_TIERS = [
  ['strict', '.btn-menu-item, [role=menuitem], [role=menuitemcheckbox], [role=menuitemradio], .popup-menu-item, .menu-item'],
  ['generic', 'li, button, a[href], [tabindex], [role=option]']
];
const MENU_SEL = '.btn-menu, [role=menu], .context-menu, .contextmenu, .popup-menu';
function itemNodes(m) {
  for (const [tier, sel] of ITEM_TIERS) {
    let nodes = [...m.querySelectorAll(sel)].filter(vis);
    nodes = nodes.filter((el, i, all) => !all.some((other, j) => j !== i && other.contains(el)));
    if (nodes.length) return {tier: tier, nodes: nodes};
  }
  // структура неизвестна: берём прямых потомков контейнера, у которых есть текст
  const kids = [...m.children].filter(vis).filter(el => labelOf(el) || el.getAttribute('aria-label') || el.getAttribute('title'));
  return {tier: kids.length ? 'children' : 'none', nodes: kids};
}
function attrsOf(el) {
  const o = {};
  for (const a of el.attributes) if (a.name !== 'style') o[a.name] = String(a.value).slice(0, 80);
  return o;
}
function itemInfo(el, idx) {
  const b = el.getBoundingClientRect();
  const text = labelOf(el), rawText = textOf(el);
  const iconEl = el.querySelector('[class*="tgico-"], .tgico');
  const iconCls = [...el.classList, ...(iconEl ? iconEl.classList : [])].find(c => /^tgico-/.test(c)) || '';
  const attrs = attrsOf(el);
  return {idx: idx, text: text, raw: markIcons(rawText), glyphs: glyphsOf(rawText),
          aria: norm(el.getAttribute('aria-label') || ''), title: norm(el.getAttribute('title') || ''),
          data: {text: el.getAttribute('data-text') || '', i18n: el.getAttribute('data-i18n') || ''},
          attrs: attrs, cls: String(el.className || ''), icon: iconCls, role: el.getAttribute('role') || '',
          tag: el.tagName.toLowerCase(),
          danger: el.classList.contains('danger') || el.getAttribute('data-danger') === 'true',
          disabled: el.classList.contains('is-disabled') || el.getAttribute('aria-disabled') === 'true' || !!el.disabled,
          rect: R(b), pt: {x: b.left + b.width / 2, y: b.top + b.height / 2}};
}
function zOf(el) {
  let z = 0, p = el;
  while (p && p !== document.documentElement) {
    const v = parseInt(getComputedStyle(p).zIndex, 10);
    if (!isNaN(v) && v > z) z = v;
    p = p.parentElement;
  }
  return z;
}
// Фактически открытое меню: видимый контейнер без «hiding», самый верхний (z-index, затем порядок в DOM)
function pickMenu() {
  const all = [...document.querySelectorAll(MENU_SEL)].filter(m => vis(m) && !m.classList.contains('hiding') && !m.closest('#__tc_root'));
  const strong = all.filter(m => m.classList.contains('active') || m.classList.contains('contextmenu') ||
    m.getAttribute('role') === 'menu' || m.classList.contains('context-menu'));
  const pool = strong.length ? strong : all.filter(m => parseFloat(getComputedStyle(m).opacity || '1') > 0.5);
  const withItems = pool.map((m, i) => ({m: m, i: i, z: zOf(m), it: itemNodes(m)})).filter(x => x.it.nodes.length);
  if (!withItems.length) return null;
  withItems.sort((a, b) => (a.z - b.z) || (a.i - b.i));
  const top = withItems[withItems.length - 1];
  return {el: top.m, tier: top.it.tier, nodes: top.it.nodes, weak: !strong.length, count: withItems.length};
}
function menu() {
  const pm = pickMenu();
  if (!pm) return {open: false, items: [], targets: targets()};
  const m = pm.el, b = m.getBoundingClientRect();
  const items = pm.nodes.map((el, i) => itemInfo(el, i));
  return {open: true, items: items, targets: targets(), cls: String(m.className || ''), role: m.getAttribute('role') || '',
          container: {id: m.id || '', cls: String(m.className || ''), role: m.getAttribute('role') || '', tier: pm.tier,
                      weak: pm.weak, menus: pm.count, rect: R(b), z: zOf(m), vw: innerWidth, vh: innerHeight}};
}

// Компактный DOM-фрагмент меню: без style/svg, длинные значения обрезаны, глифы иконок помечены {U+XXXX}
function compactHtml(el, max) {
  const c = el.cloneNode(true);
  c.querySelectorAll('svg, script, style, canvas, video').forEach(n => n.replaceWith(document.createTextNode('[' + n.tagName.toLowerCase() + ']')));
  const strip = n => {
    for (const a of [...n.attributes]) {
      if (a.name === 'style' || a.name === 'src' || a.name === 'srcset') n.removeAttribute(a.name);
      else if (a.value.length > 80) n.setAttribute(a.name, a.value.slice(0, 80) + '…');
    }
  };
  strip(c);
  c.querySelectorAll('*').forEach(strip);
  const h = markIcons(c.outerHTML);
  return h.length > max ? h.slice(0, max) + '…[обрезано, всего ' + h.length + ']' : h;
}
function menuDump() {
  const pm = pickMenu();
  const base = {url: location.href, vw: innerWidth, vh: innerHeight, targets: targets(), chat: chatState()};
  if (!pm) {
    const hidden = [...document.querySelectorAll(MENU_SEL)].slice(0, 8).map(m => ({cls: String(m.className || ''), visible: vis(m)}));
    return Object.assign(base, {open: false, items: [], html: '', containers_seen: hidden});
  }
  const m = pm.el;
  const path = [];
  for (let p = m, n = 0; p && p !== document.documentElement && n < 4; p = p.parentElement, n++)
    path.push(p.tagName.toLowerCase() + (p.id ? '#' + p.id : '') + (p.className ? '.' + String(p.className).trim().split(/\s+/).join('.') : ''));
  return Object.assign(base, {open: true, items: pm.nodes.map((el, i) => itemInfo(el, i)),
    container: {id: m.id || '', cls: String(m.className || ''), role: m.getAttribute('role') || '', tier: pm.tier, weak: pm.weak,
                menus: pm.count, rect: R(m.getBoundingClientRect()), z: zOf(m), vw: innerWidth, vh: innerHeight, path: path},
    html: compactHtml(m, 9000)});
}

// ---------------------------------------------------------------- открытый чат и меню в его шапке
function chatState() {
  const cc = document.getElementById('column-center');
  let top = null, title = '';
  if (cc) {
    for (const sel of ['.topbar .peer-title[data-peer-id]', '.chat-info [data-peer-id]', '.topbar [data-peer-id]', '.sidebar-header [data-peer-id]']) {
      const el = [...cc.querySelectorAll(sel)].find(vis);
      if (el) { top = el.getAttribute('data-peer-id'); title = textOf(el); break; }
    }
  }
  const act = [...document.querySelectorAll('#column-left .chatlist-chat.active[data-peer-id]')].find(vis);
  const row = act ? act.getAttribute('data-peer-id') : null;
  return {peer: top || row || null, source: top ? 'topbar' : (row ? 'active-row' : ''), topbar: top, activeRow: row,
          conflict: !!(top && row && top !== row), hash: location.hash, title: title};
}
// Кнопка «⋮» в шапке открытого чата. Ищется по структуре и подписи, а не по координатам.
function headerButton() {
  const cc = document.getElementById('column-center');
  if (!cc) return null;
  const ccTop = cc.getBoundingClientRect().top;
  const tiers = [['.chat-utils .btn-menu-toggle', 'chat-utils'], ['.chat-more-button', 'chat-more-button'],
                 ['.topbar .btn-menu-toggle', 'topbar-toggle'], ['.sidebar-header .btn-menu-toggle', 'header-toggle'],
                 ['.btn-menu-toggle', 'any-toggle'], ['[class*="tgico-more"]', 'tgico-more'],
                 ['button[aria-label], [role=button][aria-label], [title]', 'aria-more']];
  for (const [sel, how] of tiers) {
    let els = [...cc.querySelectorAll(sel)].filter(e => vis(e) && !e.closest('.bubbles, .chat-input, .popup, #__tc_root, .btn-menu'));
    if (how === 'aria-more') els = els.filter(e => /more|menu|ещ[её]|меню|actions|действ|ще/i.test((e.getAttribute('aria-label') || '') + ' ' + (e.getAttribute('title') || '')));
    els = els.filter(e => e.getBoundingClientRect().top < ccTop + 120);
    els.sort((a, b) => b.getBoundingClientRect().right - a.getBoundingClientRect().right);  // «⋮» — крайняя справа
    if (els.length) {
      const b = els[0].getBoundingClientRect();
      return {pt: {x: b.left + b.width / 2, y: b.top + b.height / 2}, rect: R(b), how: how, cls: String(els[0].className || ''), count: els.length};
    }
  }
  return null;
}
function peerOf(o) { return {info: peerInfo(o.pid), me: myId()}; }

function popup() {
  const ps = [...document.querySelectorAll('.popup')].filter(p => vis(p) && !p.classList.contains('hiding'));
  if (!ps.length) return {open: false};
  const p = ps[ps.length - 1];
  const checks = [...p.querySelectorAll('input[type=checkbox]')].map(inp => {
    const field = inp.closest('.checkbox-field') || inp.parentElement;
    const row = inp.closest('.popup-peer-checkbox-row') || (field && field.parentElement) || field;
    const box = (field && field.querySelector('.checkbox-box')) || field || row;
    const b = box.getBoundingClientRect(), rb = row.getBoundingClientRect();
    return {checked: !!inp.checked, label: textOf(row), box: {x: b.left + b.width / 2, y: b.top + b.height / 2, ok: b.width > 0},
            row: {x: rb.left + rb.width / 2, y: rb.top + rb.height / 2}};
  });
  const buttons = [...p.querySelectorAll('.popup-button, .popup-buttons button, .popup-footer button')].filter(vis).map(el => {
    const b = el.getBoundingClientRect();
    return {text: textOf(el), cls: el.className, danger: /\bdanger\b/.test(el.className), disabled: !!el.disabled,
            pt: {x: b.left + b.width / 2, y: b.top + b.height / 2}};
  });
  return {open: true, cls: p.className, isDelete: p.classList.contains('popup-delete-chat'),
          title: textOf(p.querySelector('.popup-title')), desc: textOf(p.querySelector('.popup-description')),
          checks: checks, buttons: buttons, count: ps.length};
}

function toggleCheck(o) {  // запасной способ, если щелчок мышью не переключил флажок
  const p = [...document.querySelectorAll('.popup')].filter(vis).pop();
  if (!p) return false;
  const inp = p.querySelectorAll('input[type=checkbox]')[o.index || 0];
  if (!inp) return false;
  inp.click();
  return !!inp.checked;
}

function folders() {
  const bar = [...document.querySelectorAll('#folders-container .menu-horizontal-div, #column-left .menu-horizontal-div')].find(vis);
  if (!bar) return {tabs: []};
  const tabs = [...bar.querySelectorAll('.menu-horizontal-div-item')].filter(vis).map(i => {
    const b = i.getBoundingClientRect();
    return {text: textOf(i), active: i.classList.contains('active'), pt: {x: b.left + b.width / 2, y: b.top + b.height / 2}};
  });
  return {tabs: tabs};
}

function rectOf(o) {  // первая видимая точка для щелчка по CSS-селектору
  for (const el of document.querySelectorAll(o.sel)) {
    if (o.skipPopup && el.closest(SKIP)) continue;
    if (!vis(el)) continue;
    const b = el.getBoundingClientRect();
    return {pt: {x: b.left + b.width / 2, y: b.top + b.height / 2}, rect: R(b), text: textOf(el)};
  }
  return null;
}

function diagnose() {
  const root = listRoot();
  const act = root ? activeScroller(root) : null;
  const sample = (act ? act.rows : []).slice(0, 2).map(r => r.outerHTML.slice(0, 700));
  const trunc = s => (s || '').slice(0, 400);
  return {url: location.href, state: pageState(), total_chatlist_chat: document.querySelectorAll('.chatlist-chat').length,
          with_peer_id: document.querySelectorAll('.chatlist-chat[data-peer-id]').length,
          archive_dialogs: document.querySelectorAll('archive-dialog').length,
          archive_container: !!document.getElementById('chats-archived-container'),
          scroller_class: act && act.sc ? act.sc.className : null, sample_rows: sample,
          menu: menu(), popup: (() => { const p = popup(); return p.open ? {cls: p.cls, title: p.title, desc: trunc(p.desc), checks: p.checks.map(c => c.label), buttons: p.buttons.map(b => b.text)} : p; })(),
          internals_sample: (() => { try { const r = act && act.rows[0]; return r ? peerInfo(r.getAttribute('data-peer-id')) : null; } catch (e) { return null; } })()};
}

// ---------------------------------------------------------------- LIVE-подсветка
const LIVE = {peer: null, slot: null, panel: null, gen: 0};
function ensureOverlay() {
  let root = document.getElementById('__tc_root');
  if (root && root.isConnected) return root;
  root = document.createElement('div');
  root.id = '__tc_root';
  root.style.cssText = 'position:fixed;left:0;top:0;width:100vw;height:100vh;pointer-events:none;z-index:2147483647;';
  root.innerHTML =
    '<div id="__tc_slot" style="position:fixed;display:none;border:2px dashed rgba(255,170,0,.9);border-radius:6px;box-sizing:border-box;background:rgba(255,170,0,.07)"></div>' +
    '<div id="__tc_frame" style="position:fixed;display:none;border:3px solid #ff2b2b;border-radius:10px;box-sizing:border-box;box-shadow:0 0 0 2px rgba(255,43,43,.28),0 0 16px rgba(255,43,43,.85)"></div>' +
    '<svg style="position:fixed;left:0;top:0;width:100vw;height:100vh;overflow:visible"><defs><marker id="__tc_ah" markerWidth="10" markerHeight="10" refX="8" refY="5" orient="auto"><path d="M0,0 L10,5 L0,10 z" fill="#ff2b2b"/></marker></defs>' +
    '<path id="__tc_arrow" d="" stroke="#ff2b2b" stroke-width="4" fill="none" marker-end="url(#__tc_ah)" style="display:none"/></svg>' +
    '<div id="__tc_panel" style="position:fixed;right:18px;top:18px;width:330px;padding:10px 12px;border-radius:12px;background:rgba(18,22,30,.93);color:#fff;font:13px/1.45 Segoe UI,system-ui,sans-serif;box-shadow:0 6px 24px rgba(0,0,0,.45);border:1px solid rgba(255,255,255,.16);display:none"></div>';
  document.documentElement.appendChild(root);
  const gen = ++LIVE.gen;
  requestAnimationFrame(() => loop(gen));
  return root;
}
function findRow(pid) {
  const root = listRoot();
  if (!root) return null;
  for (const r of rowsIn(root)) if (r.getAttribute('data-peer-id') === String(pid)) return r;
  return null;
}
function loop(gen) {
  if (gen !== LIVE.gen) return;
  const root = document.getElementById('__tc_root');
  if (!root) return;
  const frame = document.getElementById('__tc_frame'), arrow = document.getElementById('__tc_arrow');
  const slot = document.getElementById('__tc_slot'), panel = document.getElementById('__tc_panel');
  let shown = false;
  if (LIVE.peer !== null && LIVE.peer !== undefined) {
    const el = findRow(LIVE.peer);          // рамка привязана к самому элементу, а не к координатам
    if (el && vis(el)) {
      const b = el.getBoundingClientRect();
      frame.style.cssText += ';display:block;left:' + (b.left + 1) + 'px;top:' + (b.top + 1) + 'px;width:' + (b.width - 2) + 'px;height:' + (b.height - 2) + 'px';
      const pb = panel.getBoundingClientRect();
      const x2 = b.right + 8, y2 = b.top + b.height / 2;
      if (panel.style.display !== 'none' && pb.left > x2 + 40) {
        const x1 = pb.left - 4, y1 = pb.top + pb.height / 2;
        arrow.setAttribute('d', 'M' + x1 + ',' + y1 + ' C' + (x1 - 90) + ',' + y1 + ' ' + (x2 + 90) + ',' + y2 + ' ' + x2 + ',' + y2);
        arrow.style.display = 'block';
      } else arrow.style.display = 'none';
      shown = true;
    }
  }
  if (!shown) { frame.style.display = 'none'; arrow.style.display = 'none'; }
  if (LIVE.slot) {
    slot.style.cssText += ';display:block;left:' + LIVE.slot.x + 'px;top:' + LIVE.slot.y + 'px;width:' + LIVE.slot.w + 'px;height:' + LIVE.slot.h + 'px';
  } else slot.style.display = 'none';
  requestAnimationFrame(() => loop(gen));
}
function esc(s) { return String(s == null ? '' : s).replace(/[&<>]/g, c => ({'&': '&amp;', '<': '&lt;', '>': '&gt;'}[c])); }
function renderPanel() {
  const panel = document.getElementById('__tc_panel');
  if (!panel) return;
  const p = LIVE.panel;
  if (!p) { panel.style.display = 'none'; return; }
  panel.style.display = 'block';
  panel.innerHTML = '<div style="font-weight:700;color:#ff6b6b;letter-spacing:.4px">TELEGRAM CLEANER · LIVE</div>' +
    '<div>' + esc(p.account) + '</div>' +
    (p.op ? '<div style="color:#ffd27a">' + esc(p.op) + '</div>' : '') +
    (p.chat ? '<div style="font-weight:600;margin-top:4px;word-break:break-word">' + esc(p.chat) + '</div>' : '') +
    (p.stage ? '<div style="opacity:.85">' + esc(p.stage) + '</div>' : '') +
    '<div style="margin-top:4px;opacity:.9">Обработано: <b>' + esc(p.done) + '</b> · Осталось: <b>' + esc(p.left) + '</b></div>';
}
function live(o) {
  if (o.off) { const r = document.getElementById('__tc_root'); if (r) r.remove(); LIVE.gen++; return true; }
  ensureOverlay();
  if ('peer' in o) LIVE.peer = o.peer;
  if ('slot' in o) LIVE.slot = o.slot;
  if ('panel' in o) LIVE.panel = o.panel;
  renderPanel();
  return true;
}

window.__tcw = {v: V, state: pageState, snapshot: snapshot, locate: locate, peerPresence: peerPresence,
                scroll: scrollList, menu: menu, menuDump: menuDump, chatState: chatState, headerButton: headerButton, peer: peerOf,
                popup: popup, toggleCheck: toggleCheck, folders: folders, rectOf: rectOf, diagnose: diagnose, live: live};
return true;
})()
"""
