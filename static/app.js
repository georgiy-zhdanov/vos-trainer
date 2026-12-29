'use strict';

/* ============================ базовые помощники ============================ */
const $ = (sel, root) => (root || document).querySelector(sel);
const $$ = (sel, root) => Array.from((root || document).querySelectorAll(sel));

function esc(s) {
  return String(s == null ? '' : s)
    .replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;').replace(/'/g, '&#039;');
}

function toast(msg, type) {
  const box = $('#toasts');
  if (!box) return;
  const el = document.createElement('div');
  el.className = 'toast' + (type ? ' ' + type : '');
  el.textContent = msg;
  box.appendChild(el);
  setTimeout(() => { el.classList.add('hide'); setTimeout(() => el.remove(), 400); }, 3600);
}

async function api(url, opts) {
  let res;
  try {
    res = await fetch(url, opts || {});
  } catch (e) {
    throw new Error('Нет соединения с сервером');
  }
  let data = null;
  try { data = await res.json(); } catch (e) { /* not json */ }
  if (!res.ok) {
    const msg = (data && data.error) ? data.error : ('Ошибка ' + res.status);
    const err = new Error(msg);
    err.status = res.status;
    if (res.status === 401) setTimeout(() => { location.href = '/'; }, 800);
    throw err;
  }
  return data || {};
}

function postJSON(url, payload) {
  return api(url, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(payload || {})
  });
}

/* ============================== модальное окно ============================= */
const modalBackdrop = $('#modalBackdrop');
let modalBody = null;
let modalTitleEl = null;
let uploadHomeHTML = '';

function openModal() {
  if (!modalBackdrop) return;
  modalBackdrop.hidden = false;
  document.body.classList.add('modal-open');
}

function closeModal() {
  if (!modalBackdrop) return;
  modalBackdrop.hidden = true;
  document.body.classList.remove('modal-open');
  if (modalBody && uploadHomeHTML) {
    modalBody.innerHTML = uploadHomeHTML;
    bindUploadPane();
    if (modalTitleEl) modalTitleEl.textContent = 'Добавить материал';
  }
}

if (modalBackdrop) {
  modalBody = $('#modalBody');
  modalTitleEl = $('#modalTitle');
  uploadHomeHTML = modalBody.innerHTML;
  $('#modalClose').addEventListener('click', closeModal);
  modalBackdrop.addEventListener('mousedown', (e) => { if (e.target === modalBackdrop) closeModal(); });
  document.addEventListener('keydown', (e) => {
    if (e.key === 'Escape' && !modalBackdrop.hidden) closeModal();
  });
  bindUploadPane();
  const hdrBtn = $('#openUpload');
  if (hdrBtn) hdrBtn.addEventListener('click', () => openUploadModal('folder'));
}

function openUploadModal(tab) {
  if (!modalBackdrop) return;
  if (modalBody && uploadHomeHTML) {
    modalBody.innerHTML = uploadHomeHTML;
    bindUploadPane();
  }
  if (modalTitleEl) modalTitleEl.textContent = 'Добавить материал';
  switchUploadTab(tab || 'folder');
  openModal();
}

function switchUploadTab(name) {
  $$('#uploadTabs .seg-btn').forEach((b) => b.classList.toggle('active', b.dataset.tab === name));
  $$('#uploadPane .tab-pane').forEach((p) => { p.hidden = p.dataset.pane !== name; });
  if (name === 'task') buildTaskModalModules();
  if (name === 'module') loadModulePicker();
}

/* ============================ загрузка вариантов ========================== */
function bindUploadPane() {
  const tabs = $('#uploadTabs');
  if (!tabs) return;
  $$('.seg-btn', tabs).forEach((b) => b.addEventListener('click', () => switchUploadTab(b.dataset.tab)));

  const folderInput = $('#folderInput');
  const zipInput = $('#zipInput');
  const pdfInput = $('#pdfInput');
  const dzFolder = $('#dzFolder');
  const dzPdf = $('#dzPdf');

  if ($('#pickFolderBtn')) $('#pickFolderBtn').addEventListener('click', () => folderInput.click());
  if ($('#pickZipBtn')) $('#pickZipBtn').addEventListener('click', () => zipInput.click());
  if ($('#pickPdfBtn')) $('#pickPdfBtn').addEventListener('click', () => pdfInput.click());

  if (folderInput) {
    folderInput.addEventListener('change', () => {
      const entries = Array.from(folderInput.files || []).map((f) => ({
        path: f.webkitRelativePath || f.name, file: f
      }));
      submitParse(entries);
    });
  }
  if (zipInput) {
    zipInput.addEventListener('change', () => {
      if (zipInput.files && zipInput.files[0]) submitParse([{ path: zipInput.files[0].name, file: zipInput.files[0] }]);
    });
  }
  if (pdfInput) {
    pdfInput.addEventListener('change', () => {
      if (pdfInput.files && pdfInput.files[0]) submitParse([{ path: pdfInput.files[0].name, file: pdfInput.files[0] }]);
    });
  }

  function wireDrop(zone, single) {
    if (!zone) return;
    ['dragenter', 'dragover'].forEach((ev) => zone.addEventListener(ev, (e) => {
      e.preventDefault(); e.stopPropagation(); zone.classList.add('over');
    }));
    ['dragleave', 'dragend'].forEach((ev) => zone.addEventListener(ev, (e) => {
      e.preventDefault(); zone.classList.remove('over');
    }));
    zone.addEventListener('drop', async (e) => {
      e.preventDefault(); e.stopPropagation(); zone.classList.remove('over');
      let entries = await collectDropped(e.dataTransfer);
      if (single) entries = entries.filter((x) => /\.pdf$/i.test(x.path)).slice(0, 1);
      if (!entries.length) { toast('Подходящих файлов не найдено', 'bad'); return; }
      submitParse(entries);
    });
  }
  wireDrop(dzFolder, false);
  wireDrop(dzPdf, true);

  if ($('#modCreateBtn')) $('#modCreateBtn').addEventListener('click', createModule);
  if ($('#modTaskSearch')) {
    $('#modTaskSearch').addEventListener('input', (e) => {
      const q = e.target.value.trim().toLowerCase();
      $$('#modTaskList .pick-item').forEach((it) => {
        it.style.display = (!q || (it.dataset.search || '').includes(q)) ? '' : 'none';
      });
    });
  }
  if ($('#taskCreateBtn')) $('#taskCreateBtn').addEventListener('click', createTask);
  if ($('#taskText')) {
    $('#taskText').addEventListener('input', updateTaskRefCheck);
    $('#taskFiles').addEventListener('change', updateTaskRefCheck);
  }
  if ($('#taskModulesRow')) {
    $('#taskModulesRow').hidden = !(window.APP_MODULES || []).length;
  }
}

function collectFromInput(fileList) {
  return Array.from(fileList || []).map((f) => ({ path: f.webkitRelativePath || f.name, file: f }));
}

async function collectDropped(dt) {
  const items = dt && dt.items ? Array.from(dt.items) : [];
  const entries = items.map((it) => (it.webkitGetAsEntry ? it.webkitGetAsEntry() : null)).filter(Boolean);
  const out = [];
  if (!entries.length) {
    return Array.from((dt && dt.files) || []).map((f) => ({ path: f.name, file: f }));
  }
  async function walk(entry, prefix) {
    if (entry.isFile) {
      const f = await new Promise((res, rej) => entry.file(res, rej));
      out.push({ path: prefix + entry.name, file: f });
    } else if (entry.isDirectory) {
      const reader = entry.createReader();
      while (true) {
        const batch = await new Promise((res, rej) => reader.readEntries(res, rej));
        if (!batch.length) break;
        for (const en of batch) await walk(en, prefix + entry.name + '/');
      }
    }
  }
  for (const en of entries) await walk(en, '');
  return out;
}

async function submitParse(entries) {
  if (!entries || !entries.length) return;
  if (!modalBody) return;
  const totalSize = entries.reduce((s, e) => s + (e.file.size || 0), 0);
  if (totalSize > 145 * 1024 * 1024) { toast('Слишком большой объём файлов (лимит ~145 МБ)', 'bad'); return; }
  modalBody.innerHTML = '<div class="modal-loading"><div class="spinner"></div>Разбираю файлы…</div>';
  try {
    const fd = new FormData();
    entries.forEach((e) => fd.append('files', e.file, e.path || e.file.name));
    fd.append('paths', JSON.stringify(entries.map((e) => e.path || e.file.name)));
    const res = await api('/api/upload/parse', { method: 'POST', body: fd });
    openWizard(res.draft);
  } catch (ex) {
    resetUploadPane();
    openModal();
    toast(ex.message, 'bad');
  }
}

function resetUploadPane() {
  if (!modalBody || !uploadHomeHTML) return;
  modalBody.innerHTML = uploadHomeHTML;
  bindUploadPane();
}

/* --------------------------- мастер: проверка и публикация ---------------- */
const KIND_LABELS = { folder: 'папка', zip: 'ZIP-архив', pdf: 'PDF', manual: 'вручную' };
let currentDraft = null;

function autoGrow(ta) {
  if (!ta) return;
  ta.style.height = 'auto';
  ta.style.height = Math.min(ta.scrollHeight + 2, 460) + 'px';
}

function wizardTaskHTML(t, i) {
  const chips = [];
  if (t.missing && t.missing.length) chips.push(`<span class="wiz-badge bad">⚠ нет файла: ${esc(t.missing.join(', '))}</span>`);
  if (t.refs && t.refs.length && !(t.missing && t.missing.length)) chips.push(`<span class="wiz-badge ok">📎 ${esc(t.refs.join(', '))}</span>`);
  return `
  <div class="wiz-task" data-i="${i}">
    <div class="wiz-task-head">
      <span class="wiz-num">${i + 1}</span>
      ${chips.join(' ')}
      <button type="button" class="wiz-del" title="Удалить задание">✕</button>
    </div>
    <textarea class="inp wiz-text" rows="3">${esc(t.text)}</textarea>
    <input class="inp wiz-answer" placeholder="Ответ (оставьте пустым — будет самопроверка)" value="${esc(t.answer || '')}">
  </div>`;
}

function moduleChecksHTML(checkedIds) {
  const mods = window.APP_MODULES || [];
  if (!mods.length) return '<span class="muted">Модулей пока нет — можно создать позже.</span>';
  const set = new Set((checkedIds || []).map(Number));
  return mods.map((m) => `
    <label class="check-chip"><input type="checkbox" value="${m.id}" ${set.has(m.id) ? 'checked' : ''}><span>${esc(m.title)}</span></label>`).join('');
}

function openWizard(draft) {
  currentDraft = draft;
  if (!modalBody) return;
  if (modalTitleEl) modalTitleEl.textContent = draft.editing ? 'Редактирование варианта' : 'Проверка и публикация';
  const warnings = (draft.warnings || []).map((w) => `<div class="wiz-warning">⚠ ${esc(w)}</div>`).join('');
  const tasksHTML = (draft.tasks || []).map(wizardTaskHTML).join('');
  modalBody.innerHTML = `
  <div class="wizard">
    <div class="wiz-meta">
      Найдено заданий: <b>${(draft.tasks || []).length}</b> ·
      вложений: <b>${(draft.files || []).length}</b> ·
      источник: <b>${esc(KIND_LABELS[draft.kind] || draft.kind)}</b>
    </div>
    ${warnings}
    ${draft.editing ? '<div class="wiz-warning">✎ Режим редактирования: после сохранения прогресс по этому варианту будет сброшен.</div>' : ''}
    <label class="f-label" for="wizTitle">Название варианта</label>
    <input class="inp" id="wizTitle" value="${esc(draft.title || '')}" placeholder="Название демоварианта">
    <label class="f-label" for="wizDesc">Описание <span class="muted">(необязательно)</span></label>
    <textarea class="inp" id="wizDesc" rows="2" placeholder="Кратко: этап олимпиады, год, особенности">${esc(draft.description || '')}</textarea>
    <label class="f-label">Модули <span class="muted">(задания попадут в тренажёр этих тем)</span></label>
    <div class="chips-check" id="wizModules">${moduleChecksHTML(draft.module_ids || [])}</div>
    <div class="wiz-tasks-head">
      <span>Задания</span>
      <button type="button" class="linklike" id="wizAddTask">+ добавить задание</button>
    </div>
    <div id="wizTasks">${tasksHTML}</div>
    <div class="form-actions">
      <button type="button" class="btn ghost" id="wizCancel">Отмена</button>
      <button type="button" class="btn" id="wizPublish">${draft.editing ? 'Сохранить изменения' : 'Опубликовать вариант'}</button>
    </div>
  </div>`;

  $('#wizCancel').addEventListener('click', closeModal);
  $$('#wizTasks .wiz-text').forEach(autoGrow);
  $('#wizTasks').addEventListener('input', (e) => {
    if (e.target.classList && e.target.classList.contains('wiz-text')) autoGrow(e.target);
  });
  $('#wizAddTask').addEventListener('click', () => {
    const box = $('#wizTasks');
    const i = $$('.wiz-task', box).length;
    box.insertAdjacentHTML('beforeend', wizardTaskHTML({ text: '', answer: '' }, i));
    renumberWizardTasks();
    const last = box.lastElementChild;
    if (last) { const ta = $('.wiz-text', last); if (ta) { autoGrow(ta); ta.focus(); } }
  });
  $('#wizTasks').addEventListener('click', (e) => {
    const del = e.target.closest('.wiz-del');
    if (!del) return;
    const item = del.closest('.wiz-task');
    if (item) item.remove();
    renumberWizardTasks();
  });
  $('#wizPublish').addEventListener('click', publishWizard);
}

function renumberWizardTasks() {
  $$('#wizTasks .wiz-task').forEach((el, i) => {
    const num = $('.wiz-num', el);
    if (num) num.textContent = i + 1;
  });
}

async function publishWizard() {
  if (!currentDraft) return;
  const tasks = $$('#wizTasks .wiz-task').map((el) => ({
    text: $('.wiz-text', el).value.trim(),
    answer: $('.wiz-answer', el).value.trim()
  })).filter((t) => t.text.length > 0);

  if (!tasks.length) { toast('Нужно хотя бы одно задание с текстом', 'bad'); return; }
  const moduleIds = $$('#wizModules input:checked').map((x) => Number(x.value));
  const btn = $('#wizPublish');
  btn.disabled = true;
  try {
    const res = await postJSON('/api/upload/publish', {
      draft_id: currentDraft.id,
      variant_id: currentDraft.editing || null,
      title: $('#wizTitle').value,
      description: $('#wizDesc').value,
      module_ids: moduleIds,
      tasks: tasks
    });
    location.href = '/variants/' + res.variant_id;
  } catch (ex) {
    btn.disabled = false;
    toast(ex.message, 'bad');
  }
}

/* ------------------------------- модуль ---------------------------------- */
let tasksListCache = null;

async function loadTasksList() {
  if (!tasksListCache) {
    const r = await api('/api/tasks-list');
    tasksListCache = r.tasks || [];
  }
  return tasksListCache;
}

async function loadModulePicker() {
  const box = $('#modTaskList');
  if (!box) return;
  box.innerHTML = '<div class="pick-empty">Загружаю список заданий…</div>';
  try {
    const tasks = await loadTasksList();
    if (!tasks.length) {
      box.innerHTML = '<div class="pick-empty">Заданий пока нет — сначала добавьте задания (вкладка «Задание»).</div>';
      return;
    }
    box.innerHTML = tasks.map((t) => `
      <label class="pick-item" data-search="${esc((t.label + ' ' + (t.preview || '')).toLowerCase())}">
        <input type="checkbox" value="${t.id}">
        <span class="pick-info"><span class="pick-label">${esc(t.label)}</span><span class="pick-preview">${esc(t.preview || '')}</span></span>
      </label>`).join('');
  } catch (e) {
    box.innerHTML = '<div class="pick-empty">Не удалось загрузить список заданий</div>';
  }
}

async function createModule() {
  const title = $('#modTitle').value.trim();
  if (title.length < 2) { toast('Укажите название модуля', 'bad'); return; }
  const ids = $$('#modTaskList input:checked').map((x) => Number(x.value));
  const btn = $('#modCreateBtn');
  btn.disabled = true;
  try {
    await postJSON('/api/modules', { title: title, description: $('#modDesc').value.trim(), task_ids: ids });
    location.reload();
  } catch (ex) { btn.disabled = false; toast(ex.message, 'bad'); }
}

/* ------------------------------ задание ----------------------------------- */
function buildTaskModalModules() {
  const box = $('#taskModules');
  if (!box) return;
  const mods = window.APP_MODULES || [];
  box.innerHTML = mods.map((m) => `
    <label class="check-chip"><input type="checkbox" value="${m.id}"><span>${esc(m.title)}</span></label>`).join('');
}

function updateTaskRefCheck() {
  const ta = $('#taskText');
  const fc = $('#taskRefCheck');
  const fi = $('#taskFiles');
  const pickedBox = $('#taskFilesPicked');
  if (!ta || !fc) return;
  const picked = Array.from((fi && fi.files) || []).map((f) => f.name);
  if (pickedBox) {
    pickedBox.innerHTML = picked.length
      ? 'Выбрано: ' + picked.map((n) => `<span class="file-pill">${esc(n)}</span>`).join(' ')
      : '';
  }
  const refs = [...ta.value.matchAll(/\{\s*"file"\s*:\s*"([^"]+)"\s*\}/g)].map((m) => m[1]);
  const baseNames = picked.map((n) => n.split('/').pop());
  if (!refs.length) {
    fc.innerHTML = picked.length
      ? '<span class="muted">Файлы выбраны. Чтобы вставить их в текст, добавьте ссылку вида {"file":"имя файла"}</span>'
      : '';
    return;
  }
  fc.innerHTML = 'Упоминаются файлы: ' + refs.map((r) => {
    const ok = picked.includes(r) || baseNames.includes(r.split('/').pop());
    return `<span class="ref ${ok ? 'ok' : 'bad'}">${ok ? '✓' : '✗'} ${esc(r)}</span>`;
  }).join(' ');
}

async function createTask() {
  const text = $('#taskText').value.trim();
  if (text.length < 5) { toast('Текст задания слишком короткий', 'bad'); return; }
  const files = Array.from(($('#taskFiles') && $('#taskFiles').files) || []);
  const refs = [...text.matchAll(/\{\s*"file"\s*:\s*"([^"]+)"\s*\}/g)].map((m) => m[1]);
  const baseNames = files.map((f) => f.name.split('/').pop());
  const missing = refs.filter((r) => !files.some((f) => f.name === r) && !baseNames.includes(r.split('/').pop()));
  if (missing.length && !confirm('Вложения не найдены: ' + missing.join(', ') + '.\nВсё равно добавить задание?')) return;

  const fd = new FormData();
  fd.append('text', text);
  fd.append('answer', $('#taskAnswer').value.trim());
  fd.append('module_ids', JSON.stringify($$('#taskModules input:checked').map((x) => Number(x.value))));
  files.forEach((f) => fd.append('files', f, f.name));
  const btn = $('#taskCreateBtn');
  btn.disabled = true;
  try {
    const res = await api('/api/tasks', { method: 'POST', body: fd });
    location.href = '/task/' + res.task_id;
  } catch (ex) { btn.disabled = false; toast(ex.message, 'bad'); }
}

/* ============================== самопроверка ============================== */
const SC_SERVICES = [
  { name: 'GigaChat', url: 'https://giga.chat/' },
  { name: 'Яндекс Нейро', url: 'https://alice.yandex.ru/' },
  { name: 'ChatGPT', url: 'https://chatgpt.com/' },
  { name: 'DeepSeek', url: 'https://chat.deepseek.com/' },
  { name: 'Claude', url: 'https://claude.ai/' },
  { name: 'Gemini', url: 'https://gemini.google.com/app' }
];

function scPrompt(text, answer) {
  return 'Ты — эксперт по искусственному интеллекту и олимпиадным задачам. Проверь моё решение.\n\n' +
    'Условие задачи:\n' + text + '\n\n' +
    'Мой ответ:\n' + (answer || '(ответ пока не указан)') + '\n\n' +
    'Скажи, верно ли решено, и кратко объясни почему.';
}

async function copyText(t) {
  try {
    if (navigator.clipboard && navigator.clipboard.writeText) {
      await navigator.clipboard.writeText(t);
      return true;
    }
  } catch (e) { /* fallthrough */ }
  try {
    const ta = document.createElement('textarea');
    ta.value = t;
    ta.style.position = 'fixed';
    ta.style.opacity = '0';
    document.body.appendChild(ta);
    ta.select();
    const ok = document.execCommand('copy');
    ta.remove();
    return ok;
  } catch (e) { return false; }
}

function mountSelfCheck(el, opts) {
  opts = opts || {};
  const taskId = opts.taskId != null ? opts.taskId : Number(el.dataset.taskId);
  const text = opts.text != null ? opts.text : (el.dataset.taskText || '');
  let existing = opts.existing != null ? opts.existing : (parseInt(el.dataset.existing || '0', 10) || 0);
  const lastAnswer = opts.answer != null ? opts.answer : (el.dataset.lastAnswer || '');
  const onMark = opts.onMark || function () {};

  el.innerHTML = `
    <div class="sc-box">
      <div class="sc-title">🤖 Проверка через сторонние ИИ-сервисы</div>
      <p class="sc-hint">У этого задания нет эталонного ответа. Запишите своё решение ниже, скопируйте условие
        и откройте удобный сервис — он оценит ответ. Затем отметьте результат.</p>
      <textarea class="inp sc-answer" rows="3" placeholder="Мой ответ / краткое решение…">${esc(lastAnswer || '')}</textarea>
      <div class="sc-services">
        ${SC_SERVICES.map((s) => `<a class="btn ghost sm sc-svc" href="${s.url}" target="_blank" rel="noopener">${esc(s.name)} ↗</a>`).join('')}
      </div>
      <details class="sc-prompt-wrap">
        <summary>Текст запроса для сервиса (копируется автоматически при нажатии на сервис)</summary>
        <textarea class="inp sc-prompt" rows="6" readonly></textarea>
      </details>
      <div class="sc-mark">
        <span class="sc-mark-label">Результат проверки:</span>
        <button type="button" class="btn ok sm sc-yes">✅ Засчитать как верное</button>
        <button type="button" class="btn ghost sm sc-no">❌ Не засчитать</button>
        <span class="sc-state"></span>
      </div>
    </div>`;

  const ta = $('.sc-answer', el);
  const promptTa = $('.sc-prompt', el);
  const stateEl = $('.sc-state', el);
  const yesBtn = $('.sc-yes', el);
  const noBtn = $('.sc-no', el);

  function refreshPrompt() { promptTa.value = scPrompt(text, ta.value.trim()); }
  function showState() {
    if (existing === 1) stateEl.innerHTML = '<span class="st ok">отмечено: верно</span>';
    else if (existing === -1) stateEl.innerHTML = '<span class="st bad">отмечено: неверно</span>';
    else stateEl.innerHTML = '';
  }
  refreshPrompt();
  showState();

  ta.addEventListener('input', refreshPrompt);

  $$('.sc-svc', el).forEach((a) => {
    a.addEventListener('click', async () => {
      refreshPrompt();
      const ok = await copyText(promptTa.value);
      if (ok) toast('Условие задачи скопировано — вставьте его в чат сервиса (Ctrl+V)');
      else {
        $('.sc-prompt-wrap', el).open = true;
        promptTa.focus(); promptTa.select();
        toast('Скопируйте текст запроса вручную (он выделен ниже)', 'bad');
      }
    });
  });

  async function mark(ok) {
    try {
      await postJSON('/api/self-check', { task_id: taskId, correct: ok, answer: ta.value.trim() });
      existing = ok ? 1 : -1;
      showState();
      onMark(ok);
    } catch (ex) { toast(ex.message, 'bad'); }
  }
  yesBtn.addEventListener('click', () => mark(true));
  noBtn.addEventListener('click', () => mark(false));
}

/* ============================== страница варианта ========================= */
function updateVariantSidebar(num, status) {
  if (num == null || num === '') return;
  const el = document.querySelector('.task-nav .tn[data-num="' + num + '"]');
  if (el) {
    if (status === 'correct') { el.classList.remove('wrong'); el.classList.add('correct'); }
    else if (status === 'wrong' && !el.classList.contains('correct')) { el.classList.add('wrong'); }
  }
  const all = $$('.task-nav .tn');
  if (!all.length) return;
  const c = all.filter((x) => x.classList.contains('correct')).length;
  const w = all.filter((x) => x.classList.contains('wrong')).length;
  const elC = $('#vpCorrect'); if (elC) elC.textContent = c;
  const elS = $('#vpSolved'); if (elS) elS.textContent = c + w;
  const bar = $('#vpBar'); if (bar) bar.style.width = Math.round(100 * c / all.length) + '%';
}

function initAnswerZones() {
  $$('.answer-zone').forEach((zone) => {
    const taskId = zone.dataset.task;
    const num = zone.dataset.num != null ? zone.dataset.num : null;
    const input = $('.answer-input', zone);
    const btn = $('.check-btn', zone);
    const fb = $('.feedback', zone);
    const revealBtn = $('.reveal-btn', zone);

    let busy = false;
    async function check() {
      if (busy) return;
      const val = input.value.trim();
      if (!val) { input.focus(); return; }
      busy = true;
      try {
        const res = await postJSON('/api/check', { task_id: Number(taskId), answer: val });
        if (res.has_answer === false) {
          fb.className = 'feedback info';
          fb.textContent = 'У этой задачи нет эталонного ответа.';
          return;
        }
        if (res.correct) {
          fb.className = 'feedback ok';
          fb.innerHTML = '✅ Верно!';
          zone.classList.add('solved');
        } else {
          fb.className = 'feedback bad';
          fb.innerHTML = '❌ Неверно. Правильный ответ: <b>' + esc(res.expected) + '</b>';
        }
        updateVariantSidebar(num, res.correct ? 'correct' : 'wrong');
      } catch (ex) {
        toast(ex.message, 'bad');
      } finally {
        busy = false;
      }
    }
    btn.addEventListener('click', check);
    input.addEventListener('keydown', (e) => { if (e.key === 'Enter') { e.preventDefault(); check(); } });

    if (revealBtn) {
      revealBtn.addEventListener('click', async () => {
        try {
          const r = await api('/api/reveal/' + taskId);
          if (r.has_answer) {
            fb.className = 'feedback info';
            fb.innerHTML = 'Правильный ответ: <b>' + esc(r.answer) + '</b>';
          } else {
            fb.className = 'feedback info';
            fb.textContent = 'Эталонного ответа нет — воспользуйтесь самопроверкой.';
          }
        } catch (ex) { toast(ex.message, 'bad'); }
      });
    }
  });
}

function initSelfChecks() {
  $$('.selfcheck').forEach((el) => {
    mountSelfCheck(el, {
      onMark: (ok) => updateVariantSidebar(el.dataset.taskNum, ok ? 'correct' : 'wrong')
    });
  });
}

function initVariantActions() {
  const editBtn = $('#editVariantBtn');
  if (editBtn) {
    editBtn.addEventListener('click', async () => {
      try {
        const r = await api('/api/variants/' + editBtn.dataset.vid + '/edit-draft');
        openModal();
        openWizard(r.draft);
      } catch (ex) { toast(ex.message, 'bad'); }
    });
  }
  const delBtn = $('#deleteVariantBtn');
  if (delBtn) {
    delBtn.addEventListener('click', async () => {
      if (!confirm('Удалить вариант вместе со всеми заданиями и прогрессом?')) return;
      try {
        await postJSON('/api/variants/' + delBtn.dataset.vid + '/delete', {});
        location.href = '/variants';
      } catch (ex) { toast(ex.message, 'bad'); }
    });
  }
  const resetBtn = $('#resetProgressBtn');
  if (resetBtn) {
    resetBtn.addEventListener('click', async () => {
      if (!confirm('Сбросить мой прогресс по этому варианту?')) return;
      try {
        await postJSON('/api/variants/' + resetBtn.dataset.vid + '/reset', {});
        location.reload();
      } catch (ex) { toast(ex.message, 'bad'); }
    });
  }
}

/* ================================ тренажёр ================================ */
function initTrainer() {
  const root = $('#trainerRoot');
  if (!root) return;
  const moduleId = root.dataset.module || '';
  let seen = [];
  let solved = 0, correct = 0, streak = 0;

  function updateStats() {
    const a = $('#trSolved'); if (a) a.textContent = solved;
    const b = $('#trCorrect'); if (b) b.textContent = correct;
    const c = $('#trStreak'); if (c) c.textContent = streak;
  }

  async function next() {
    root.innerHTML = '<div class="trainer-loading"><div class="spinner"></div>Загружаю задание…</div>';
    try {
      const res = await api('/api/trainer/next?module=' + encodeURIComponent(moduleId) + '&seen=' + seen.join(','));
      if (res.done) { showSummary(); return; }
      seen.push(res.task.id);
      renderTask(res.task);
    } catch (ex) {
      root.innerHTML = '<div class="trainer-loading">Ошибка: ' + esc(ex.message) + '</div>';
    }
  }

  function renderTask(t) {
    root.innerHTML = `
      <div class="tr-topline">
        <span class="tr-source">${esc(t.source)}</span>
      </div>
      <div class="task-text">${t.html}</div>
      <div class="tr-zone"></div>`;
    const zone = $('.tr-zone', root);

    if (t.has_answer) {
      zone.innerHTML = `
        <div class="answer-row">
          <input class="inp answer-input" placeholder="Введите ответ…" autocomplete="off">
          <button class="btn check-btn" type="button">Проверить</button>
        </div>
        <div class="feedback"></div>
        <div class="answer-actions">
          <button class="linklike reveal-btn" type="button">Не знаю — показать ответ</button>
          <button class="btn next-btn" type="button" hidden>Дальше →</button>
        </div>`;
      const input = $('.answer-input', zone);
      const btn = $('.check-btn', zone);
      const fb = $('.feedback', zone);
      const nextBtn = $('.next-btn', zone);
      const revealBtn = $('.reveal-btn', zone);
      let answered = false;
      let busy = false;

      async function check() {
        if (answered || busy) return;
        const val = input.value.trim();
        if (!val) { input.focus(); return; }
        busy = true;
        try {
          const res = await postJSON('/api/check', { task_id: t.id, answer: val });
          if (res.has_answer === false) { swapToSelfCheck(); return; }
          answered = true;
          solved += 1;
          if (res.correct) {
            correct += 1; streak += 1;
            fb.className = 'feedback ok';
            fb.innerHTML = '✅ Верно!';
          } else {
            streak = 0;
            fb.className = 'feedback bad';
            fb.innerHTML = '❌ Неверно. Правильный ответ: <b>' + esc(res.expected) + '</b>';
          }
          updateStats();
          input.disabled = true;
          btn.disabled = true;
          revealBtn.hidden = true;
          nextBtn.hidden = false;
          nextBtn.focus();
        } catch (ex) {
          toast(ex.message, 'bad');
        } finally {
          busy = false;
        }
      }
      btn.addEventListener('click', check);
      input.addEventListener('keydown', (e) => { if (e.key === 'Enter') { e.preventDefault(); check(); } });
      revealBtn.addEventListener('click', async () => {
        if (answered) return;
        try {
          const r = await api('/api/reveal/' + t.id);
          answered = true;
          streak = 0;
          updateStats();
          fb.className = 'feedback info';
          if (r.has_answer) fb.innerHTML = 'Правильный ответ: <b>' + esc(r.answer) + '</b>';
          else fb.textContent = 'Эталонного ответа нет.';
          input.disabled = true;
          btn.disabled = true;
          revealBtn.hidden = true;
          nextBtn.hidden = false;
        } catch (ex) { toast(ex.message, 'bad'); }
      });
      nextBtn.addEventListener('click', () => { nextBtn.disabled = true; next(); });
      input.focus();

      function swapToSelfCheck() {
        zone.innerHTML = '';
        renderSelfCheck(zone, t);
      }
    } else {
      renderSelfCheck(zone, t);
    }
  }

  function renderSelfCheck(zone, t) {
    zone.innerHTML = '<div class="selfcheck"></div><div class="tr-next-row"><button class="btn next-btn" type="button" hidden>Дальше →</button></div>';
    const el = $('.selfcheck', zone);
    const nextBtn = $('.next-btn', zone);
    let marked = null;
    mountSelfCheck(el, {
      taskId: t.id,
      text: t.text,
      existing: 0,
      onMark: (ok) => {
        if (marked === null) {
          solved += 1;
          if (ok) { correct += 1; streak += 1; } else { streak = 0; }
        } else if (marked !== ok) {
          if (ok) { correct += 1; streak += 1; } else { correct -= 1; streak = 0; }
        }
        marked = ok;
        updateStats();
        nextBtn.hidden = false;
      }
    });
    nextBtn.addEventListener('click', () => { nextBtn.disabled = true; next(); });
  }

  function showSummary() {
    const acc = solved ? Math.round(100 * correct / solved) : 0;
    root.innerHTML = `
      <div class="trainer-summary">
        <div class="ts-emoji">🏁</div>
        <h2>Тренировка завершена</h2>
        <p>Решено заданий: <b>${solved}</b> · верно: <b>${correct}</b> · точность: <b>${acc}%</b></p>
        <div class="hero-actions">
          <button class="btn" id="trAgain" type="button">Пройти ещё раз</button>
          <a class="btn ghost" href="/trainer">К выбору темы</a>
        </div>
      </div>`;
    $('#trAgain').addEventListener('click', () => {
      seen = []; solved = 0; correct = 0; streak = 0;
      updateStats();
      next();
    });
  }

  next();
}

/* ================================ прочее ================================== */
function initDeleteButtons() {
  const modBtn = $('#deleteModuleBtn');
  if (modBtn) {
    modBtn.addEventListener('click', async () => {
      if (!confirm('Удалить модуль? Задания останутся в каталоге и вариантах.')) return;
      try {
        await postJSON('/api/modules/' + modBtn.dataset.mid + '/delete', {});
        location.href = '/catalog';
      } catch (ex) { toast(ex.message, 'bad'); }
    });
  }
  const taskBtn = $('#deleteTaskBtn');
  if (taskBtn) {
    taskBtn.addEventListener('click', async () => {
      if (!confirm('Удалить это задание?')) return;
      try {
        await postJSON('/api/tasks/' + taskBtn.dataset.tid + '/delete', {});
        location.href = '/catalog';
      } catch (ex) { toast(ex.message, 'bad'); }
    });
  }
}

/* ================================ запуск ================================== */
initAnswerZones();
initSelfChecks();
initVariantActions();
initTrainer();
initDeleteButtons();
