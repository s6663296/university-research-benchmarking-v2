// 簡報版面編輯：在下載頁的預覽上拖拉、縮放框，調整三類字級，管理版型。
// 伺服器回傳 _deck_editor.html 片段；每次修改都存檔並換成重組後的片段（預覽即下載的成品）。
(() => {
  const SLIDE_W = 12192000, SLIDE_H = 6858000, MIN = 180000;
  const SNAP = SLIDE_W * 0.01;                 // 吸附距離：投影片寬 1%
  const STEP = SLIDE_W * 0.0025, BIG_STEP = SLIDE_W * 0.02;
  const UNDO_MAX = 50;
  const undo = [];
  let editing = false, selectedRole = null;

  const preview = () => document.getElementById('deck-preview');
  const toggle = () => document.querySelector('.deck-edit-toggle');
  const editor = () => document.getElementById('deck-editor');

  function currentPick() {
    return document.querySelector('.deck-pick[aria-pressed=true]') || document.querySelector('.deck-pick');
  }
  function editorUrl(pick, page, part) {
    const url = pick.getAttribute('hx-get').replace('/preview/', '/deck-editor/');
    const q = new URLSearchParams();
    if (page) { q.set('page', page); q.set('part', part || 0); }
    return q.toString() ? `${url}?${q}` : url;
  }

  async function swap(response) {
    const html = await response.text();
    preview().innerHTML = html;
    if (window.htmx) htmx.process(preview());
    init();
  }
  async function load(url) {
    preview().classList.add('htmx-request');
    try {
      const r = await fetch(url);
      if (r.ok) await swap(r);
      else if (!editor()) leave();       // 進不了編輯器（例如全院總結已過時）：回到一般預覽
    } finally {
      preview().classList.remove('htmx-request');
    }
  }
  // 送出修改；回傳 HTTP 狀態碼（成功時已換上新片段）
  async function post(path, values, remember = true) {
    const ed = editor();
    if (!ed) return 0;
    if (remember) {
      undo.push(ed.dataset.layout);
      if (undo.length > UNDO_MAX) undo.shift();
    }
    const body = new FormData();
    ed.querySelectorAll('#dl-context input').forEach(i => body.append(i.name, i.value));
    Object.entries(values).forEach(([k, v]) => body.set(k, v));
    preview().classList.add('htmx-request');
    try {
      const r = await fetch(path, { method: 'POST', body });
      if (r.ok) await swap(r);
      else if (remember) undo.pop();
      return r.status;
    } finally {
      preview().classList.remove('htmx-request');
    }
  }

  // ---- 進出編輯模式、切換簡報 ----
  function leave() {
    editing = false;
    selectedRole = null;
    const t = toggle();
    t.setAttribute('aria-pressed', 'false');
    t.textContent = '編輯版面';
    htmx.ajax('GET', currentPick().getAttribute('hx-get'), { target: '#deck-preview' });
  }
  function setEditing(on) {
    editing = on;
    const t = toggle();
    t.setAttribute('aria-pressed', on);
    t.textContent = on ? '完成' : '編輯版面';
    const pick = currentPick();
    if (on) load(editorUrl(pick));
    else htmx.ajax('GET', pick.getAttribute('hx-get'), { target: '#deck-preview' });
  }
  document.addEventListener('click', e => {
    if (e.target.closest('.deck-edit-toggle')) { setEditing(!editing); return; }
    const pick = e.target.closest('.deck-pick');
    if (pick && editing) {           // 編輯中切換系所：停在同一個邏輯頁
      e.preventDefault();
      e.stopPropagation();
      document.querySelectorAll('.deck-pick').forEach(b => b.setAttribute('aria-pressed', b === pick));
      const ed = editor();
      load(editorUrl(pick, ed && ed.dataset.page, ed && ed.dataset.part));
    }
  }, true);

  // ---- 框的幾何 ----
  const emuOf = box => box.dataset.emu.split(',').map(Number);
  function place(box, [x, y, w, h]) {
    box.dataset.emu = [x, y, w, h].map(Math.round).join(',');
    const cq = v => `${(v / SLIDE_W * 100).toFixed(3)}cqw`;
    Object.assign(box.style, { left: cq(x), top: cq(y), width: cq(w), height: cq(h) });
  }
  function clamp([x, y, w, h]) {
    w = Math.min(Math.max(w, MIN), SLIDE_W);
    h = Math.min(Math.max(h, MIN), SLIDE_H);
    return [Math.min(Math.max(x, 0), SLIDE_W - w), Math.min(Math.max(y, 0), SLIDE_H - h), w, h];
  }
  function markOverlaps() {
    const boxes = [...document.querySelectorAll('.dl-box')];
    const rects = boxes.map(emuOf);
    boxes.forEach((b, i) => b.classList.toggle('dl-overlap', rects.some((r, j) => j !== i
      && rects[i][0] < r[0] + r[2] && r[0] < rects[i][0] + rects[i][2]
      && rects[i][1] < r[1] + r[3] && r[1] < rects[i][1] + rects[i][3])));
  }
  // 吸附：其他框的邊與中線、投影片邊界與中線
  function targets(self, axis) {
    const out = axis === 'x' ? [0, SLIDE_W / 2, SLIDE_W] : [0, SLIDE_H / 2, SLIDE_H];
    document.querySelectorAll('.dl-box').forEach(b => {
      if (b === self) return;
      const [x, y, w, h] = emuOf(b);
      out.push(...(axis === 'x' ? [x, x + w / 2, x + w] : [y, y + h / 2, y + h]));
    });
    return out;
  }
  function snapDelta(edges, list) {
    let best = null;
    for (const e of edges) for (const t of list) {
      const d = t - e;
      if (Math.abs(d) <= SNAP && (best === null || Math.abs(d) < Math.abs(best))) best = d;
    }
    return best || 0;
  }

  // ---- 選取 ----
  function select(box) {
    document.querySelectorAll('.dl-box').forEach(b => {
      b.classList.toggle('dl-selected', b === box);
      b.querySelectorAll('.dl-h').forEach(h => h.remove());
    });
    selectedRole = box ? box.dataset.role : null;
    const ed = editor();
    const reset = ed && ed.querySelector('[data-action=reset-box]');
    if (reset) reset.disabled = !box || box.dataset.layer === 'default';
    const remove = ed && ed.querySelector('[data-action=remove-box]');
    if (remove) remove.disabled = !box;
    if (!box) return;
    for (const dir of ['nw', 'n', 'ne', 'e', 'se', 's', 'sw', 'w']) {
      const h = document.createElement('span');
      h.className = 'dl-h';
      h.dataset.dir = dir;
      box.appendChild(h);
    }
  }
  const selected = () => document.querySelector('.dl-box.dl-selected');
  const scopeValue = () => (editor().querySelector('input[name=dl-scope]:checked') || {}).value || 'type';

  // 移除選取的元件：範圍同「同類頁面／只有此頁」，可用 Ctrl+Z 或面板上的「還原」找回
  function removeBox(box) {
    selectedRole = null;
    return post('/deck-layout/hide', { page_type: box.dataset.pageType, role: box.dataset.name, scope: scopeValue(),
                                       hidden: '1' });
  }

  function saveBox(box) {
    const [x, y, w, h] = emuOf(box);
    return post('/deck-layout/box', { page_type: box.dataset.pageType, role: box.dataset.name, scope: scopeValue(),
                                      x, y, w, h });
  }

  // ---- 拖拉與縮放 ----
  function startDrag(e, box) {
    const slide = box.closest('.deck-slide');
    const scale = SLIDE_W / slide.getBoundingClientRect().width;     // 每個螢幕像素的 EMU
    const dir = e.target.classList.contains('dl-h') ? e.target.dataset.dir : null;
    const start = emuOf(box), sx = e.clientX, sy = e.clientY;
    let moved = false;
    box.setPointerCapture(e.pointerId);

    function move(ev) {
      const dx = (ev.clientX - sx) * scale, dy = (ev.clientY - sy) * scale;
      if (!moved && Math.hypot(ev.clientX - sx, ev.clientY - sy) < 3) return;
      moved = true;
      let [x, y, w, h] = start;
      if (!dir) {
        x += dx; y += dy;
        if (!ev.altKey) {
          x += snapDelta([x, x + w / 2, x + w], targets(box, 'x'));
          y += snapDelta([y, y + h / 2, y + h], targets(box, 'y'));
        }
      } else {
        if (dir.includes('w')) { x += dx; w -= dx; }
        if (dir.includes('e')) w += dx;
        if (dir.includes('n')) { y += dy; h -= dy; }
        if (dir.includes('s')) h += dy;
        if (!ev.altKey) {
          if (dir.includes('w')) { const d = snapDelta([x], targets(box, 'x')); x += d; w -= d; }
          if (dir.includes('e')) w += snapDelta([x + w], targets(box, 'x'));
          if (dir.includes('n')) { const d = snapDelta([y], targets(box, 'y')); y += d; h -= d; }
          if (dir.includes('s')) h += snapDelta([y + h], targets(box, 'y'));
        }
        if (w < MIN) { if (dir.includes('w')) x -= MIN - w; w = MIN; }
        if (h < MIN) { if (dir.includes('n')) y -= MIN - h; h = MIN; }
      }
      place(box, clamp([x, y, w, h]));
      markOverlaps();
    }
    function up() {
      box.removeEventListener('pointermove', move);
      box.removeEventListener('pointerup', up);
      box.removeEventListener('pointercancel', up);
      if (moved) saveBox(box);
    }
    box.addEventListener('pointermove', move);
    box.addEventListener('pointerup', up);
    box.addEventListener('pointercancel', up);
  }

  // ---- 對話框（不用 confirm/prompt） ----
  function ask(text, withInput = false, value = '') {
    const dialog = editor().querySelector('.dl-dialog');
    dialog.querySelector('.dl-dialog-text').textContent = text;
    const input = dialog.querySelector('.dl-dialog-input');
    input.hidden = !withInput;
    input.value = value;
    dialog.returnValue = '';
    dialog.showModal();
    if (withInput) input.focus();
    return new Promise(resolve => dialog.addEventListener('close', () => {
      resolve(dialog.returnValue === 'ok' ? (withInput ? input.value.trim() : true) : null);
    }, { once: true }));
  }

  async function savePreset(name, overwrite) {
    const status = await post('/deck-layout/presets/save', { preset_name: name, overwrite: overwrite ? '1' : '' }, false);
    if (status === 409 && await ask(`已有「${name}」，要覆寫嗎？`)) {
      await post('/deck-layout/presets/save', { preset_name: name, overwrite: '1' }, false);
    }
  }

  async function action(name, button) {
    const ed = editor();
    const preset = ed.querySelector('.dl-preset').value;
    if (name === 'font-up' || name === 'font-down') {
      const row = button.closest('.dl-font');
      const pct = Number(row.dataset.pct) + (name === 'font-up' ? 10 : -10);
      return post('/deck-layout/font', { kind: row.dataset.kind, pct: Math.min(Math.max(pct, 50), 200) });
    }
    if (name === 'remove-box') {
      const box = selected();
      return box && removeBox(box);
    }
    if (name === 'restore') {
      return post('/deck-layout/hide', { page_type: button.dataset.pageType, role: button.dataset.name, hidden: '0' });
    }
    if (name === 'reset-box') {
      const box = selected();
      return box && post('/deck-layout/reset', { page_type: box.dataset.pageType, role: box.dataset.name });
    }
    if (name === 'reset-all') {
      return await ask('還原成系統預設版面？') && post('/deck-layout/reset', { all: '1' });
    }
    if (name === 'preset-apply') {
      return preset && await ask(`套用「${preset}」？目前的調整若沒存成版型會被取代。`)
        && post('/deck-layout/presets/apply', { preset_name: preset });
    }
    if (name === 'preset-save') {
      const value = await ask('版型名稱', true, preset);
      return value && savePreset(value, false);
    }
    if (name === 'preset-overwrite') {
      return preset && await ask(`用目前版面覆寫「${preset}」？`) && savePreset(preset, true);
    }
    if (name === 'preset-delete') {
      return preset && await ask(`刪除「${preset}」？`) && post('/deck-layout/presets/delete', { preset_name: preset }, false);
    }
  }

  // ---- 每次換上新片段後 ----
  function init() {
    const ed = editor();
    if (!ed) return;
    editing = true;
    const t = toggle();
    if (t) { t.setAttribute('aria-pressed', 'true'); t.textContent = '完成'; }
    markOverlaps();
    const again = selectedRole && ed.querySelector(`.dl-box[data-role="${selectedRole}"]`);
    select(again || null);
    ed.querySelectorAll('.dl-box').forEach(box => {
      box.addEventListener('pointerdown', e => {
        if (e.button !== 0) return;
        if (!box.classList.contains('dl-selected')) select(box);
        box.focus({ preventScroll: true });
        startDrag(e, box);
      });
    });
    ed.querySelector('.dl-page-select').addEventListener('change', e => {
      const [page, part] = e.target.value.split('|');
      load(editorUrl(currentPick(), page, part));
    });
    ed.querySelector('.dl-panel').addEventListener('click', e => {
      const b = e.target.closest('button[data-action]');
      if (b && !b.disabled) action(b.dataset.action, b);
    });
  }

  // ---- 鍵盤：方向鍵微調、Ctrl+Z 復原、Esc 取消選取 ----
  let nudgeTimer = null, nudged = false;
  document.addEventListener('keydown', e => {
    const ed = editor();
    if (!ed || e.target.closest('input, select, textarea, dialog')) return;
    if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === 'z') {
      e.preventDefault();
      if (undo.length) post('/deck-layout/replace', { layout: undo.pop() }, false);
      return;
    }
    const box = selected();
    if (!box) return;
    if (e.key === 'Escape') { select(null); return; }
    if (e.key === 'Delete' || e.key === 'Backspace') { e.preventDefault(); removeBox(box); return; }
    const d = e.shiftKey ? BIG_STEP : STEP;
    const delta = { ArrowLeft: [-d, 0], ArrowRight: [d, 0], ArrowUp: [0, -d], ArrowDown: [0, d] }[e.key];
    if (!delta) return;
    e.preventDefault();
    const [x, y, w, h] = emuOf(box);
    place(box, clamp([x + delta[0], y + delta[1], w, h]));
    markOverlaps();
    nudged = true;
    clearTimeout(nudgeTimer);
  });
  // 只有方向鍵真的移動過框才存檔（在下拉選單、單選鈕上按方向鍵不算）
  document.addEventListener('keyup', e => {
    const box = selected();
    if (!box || !nudged || !e.key.startsWith('Arrow')) return;
    nudged = false;
    clearTimeout(nudgeTimer);
    nudgeTimer = setTimeout(() => saveBox(box), 300);
  });

  // 編輯中不讓一般預覽蓋掉編輯片段（例如頁面載入時的預覽請求比「編輯版面」晚回來）
  document.addEventListener('htmx:beforeSwap', e => {
    if (editing && e.detail.target && e.detail.target.id === 'deck-preview') e.detail.shouldSwap = false;
  });
  // 按「完成」換回一般預覽後，退出編輯狀態
  document.addEventListener('htmx:afterSwap', e => {
    if (e.target.id === 'deck-preview' && !editor()) {
      editing = false;
      selectedRole = null;
      const t = toggle();
      if (t) { t.setAttribute('aria-pressed', 'false'); t.textContent = '編輯版面'; }
    }
  });
})();
