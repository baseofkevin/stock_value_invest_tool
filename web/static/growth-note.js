/* 读财报笔记：抽屉 + 实时保存。
 *
 * 为什么是"自动保存"而不是"保存按钮"
 * ----------------------------------
 * 读财报是一边翻 PDF 一边写的过程，中途断网、切窗口、笔记本没电都发生过。
 * 让人每写一段就点一次保存，一定会丢东西；所以这里做三层：
 *
 *   1. 输入停 1.5 秒 → POST 落库（正常路径，肉眼看不到延迟）；
 *   2. 每 300 毫秒往 localStorage 写一份草稿（断网/关页面时的底线）；
 *   3. 保存失败就标记 dirty，3 秒后重试；`online` 事件来了立刻重试。
 *
 * 草稿和服务端正文不一致时**不自动覆盖**：打开抽屉会给一条"恢复草稿 / 丢弃"的
 * 提示。自动套用草稿看似体贴，实际会在"你在另一台机器上写完并保存"之后
 * 把旧内容盖回去——那是数据丢失，不是便利。
 *
 * 三处口径：debounce 1.5s / 草稿 300ms / 重试 3s。改之前先想清楚"慢网下谁先到"。
 */
(function () {
  'use strict';

  var SAVE_DEBOUNCE = 1500;   /* 输入停顿多久算"这一段写完了" */
  var DRAFT_EVERY = 300;      /* 草稿快照的最小间隔（输入很快时不至于每个键都写盘） */
  var RETRY_AFTER = 3000;     /* 保存失败后多久重试 */
  var RETRY_MAX = 6;

  var $ = function (sel, root) { return (root || document).querySelector(sel); };

  var drawer = $('#note-drawer');
  if (!drawer) { return; }          /* 空状态页没有抽屉 */

  var body = $('#note-body');
  var status = $('#note-status');
  var chars = $('#note-chars');
  var meta = $('#note-meta');
  var nameEl = $('#note-name');
  var restore = $('#note-restore');
  var pdfLink = $('#note-pdf');
  var copyBtn = $('#note-copy');

  var cur = null;             /* {period, symbol, name} —— 抽屉此刻在写谁 */
  var serverBody = '';        /* 服务端最后一次确认的正文（用来判断草稿是否有差异） */
  var dirty = false;          /* 有内容还没落到库 */
  var saving = false;
  var saveTimer = null;
  var draftTimer = null;
  var retryTimer = null;
  var retryCount = 0;

  function draftKey(p, s) { return 'sng:draft:' + p + ':' + s; }

  function setStatus(text, tone) {
    status.textContent = text;
    status.className = 'note-status' + (tone ? ' ' + tone : '');
  }

  function clock(iso) {
    if (!iso) { return '—'; }
    var d = new Date(iso);
    if (isNaN(d.getTime())) { return iso; }
    var p = function (n) { return (n < 10 ? '0' : '') + n; };
    return p(d.getHours()) + ':' + p(d.getMinutes()) + ':' + p(d.getSeconds());
  }

  /* ---------------------------------------------------------------- 草稿 */

  function writeDraft() {
    if (!cur) { return; }
    try {
      localStorage.setItem(draftKey(cur.period, cur.symbol), body.value);
    } catch (e) { /* 隐私模式 / 配额满：草稿只是兜底，写不进去不拦主流程 */ }
  }

  function scheduleDraft() {
    if (draftTimer) { return; }
    draftTimer = setTimeout(function () {
      draftTimer = null;
      writeDraft();
    }, DRAFT_EVERY);
  }

  function readDraft(p, s) {
    try {
      var v = localStorage.getItem(draftKey(p, s));
      return v === null ? null : v;
    } catch (e) { return null; }
  }

  function clearDraft(p, s) {
    try { localStorage.removeItem(draftKey(p, s)); } catch (e) { /* 同上 */ }
  }

  /* ---------------------------------------------------------------- 保存 */

  function snapshot() {
    return cur
      ? { period: cur.period, symbol: cur.symbol, body: body.value }
      : null;
  }

  function markDirty() {
    dirty = true;
    setStatus('未保存…', 'warn');
  }

  function saveNow() {
    if (!cur || !dirty) { return; }
    if (saving) { return; }             /* 一次只发一个；回来时若又脏了会再发一次 */
    var payload = snapshot();
    if (!payload) { return; }
    saving = true;
    setStatus('保存中…', 'busy');

    fetch('/growth/note', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(payload)
    }).then(function (resp) {
      if (!resp.ok) { throw new Error('HTTP ' + resp.status); }
      return resp.json();
    }).then(function (data) {
      saving = false;
      retryCount = 0;
      if (!data || data.ok !== true) { throw new Error((data && data.error) || '保存失败'); }
      serverBody = payload.body;
      /* 只清"这一次保存的那份"草稿：保存期间又输入了新内容时，草稿必须留着 */
      if (body.value === payload.body) {
        dirty = false;
        clearDraft(payload.period, payload.symbol);
        setStatus('已保存 ' + clock(data.updated_at), 'ok');
      } else {
        setStatus('继续输入…', 'busy');
        scheduleSave();
      }
      syncRowBadge(payload.period, payload.symbol, (payload.body || '').length);
    }).catch(function (err) {
      saving = false;
      retryCount += 1;
      setStatus('保存失败（' + err.message + '）' + (retryCount <= RETRY_MAX ? '，稍后重试' : ''), 'bad');
      clearTimeout(retryTimer);
      if (retryCount <= RETRY_MAX) {
        retryTimer = setTimeout(saveNow, RETRY_AFTER);
      }
    });
  }

  function scheduleSave() {
    clearTimeout(saveTimer);
    saveTimer = setTimeout(function () {
      saveTimer = null;
      saveNow();
    }, SAVE_DEBOUNCE);
  }

  /* 表格里那颗按钮的字（"写笔记" ↔ "已写 N 字"），保存后立刻跟上，
     不用刷页面。 */
  function syncRowBadge(period, symbol, n) {
    var row = document.querySelector(
      'tr[data-period="' + period + '"][data-symbol="' + symbol + '"]');
    if (!row) { return; }
    var btn = row.querySelector('.note-btn');
    if (!btn) { return; }
    btn.textContent = n ? '已写 ' + n + ' 字' : '写笔记';
    btn.classList.toggle('has', n > 0);
    btn.dataset.chars = String(n);
  }

  /* ---------------------------------------------------------------- 抽屉 */

  function open(period, symbol, name, pdfUrl, path) {
    if (cur && (cur.period !== period || cur.symbol !== symbol) && dirty) {
      clearTimeout(saveTimer);
      saveNow();                        /* 换人之前把上一位的存掉 */
    }
    cur = { period: period, symbol: symbol, name: name };
    serverBody = '';
    dirty = false;
    retryCount = 0;
    body.value = '';
    chars.textContent = '0';
    nameEl.textContent = name || symbol;
    meta.textContent = '报告期末 ' + period;
    restore.hidden = true;
    setStatus('读取中…', 'busy');
    if (pdfUrl) { pdfLink.href = pdfUrl; pdfLink.hidden = false; }
    else { pdfLink.hidden = true; }
    copyBtn.hidden = !path;
    copyBtn.dataset.path = path || '';

    fetch('/growth/note?period=' + encodeURIComponent(period) +
          '&symbol=' + encodeURIComponent(symbol))
      .then(function (r) { return r.json(); })
      .then(function (data) {
        serverBody = (data && data.body) || '';
        body.value = serverBody;
        chars.textContent = String(body.value.length);
        var saved = data && data.updated_at;
        setStatus(saved ? '已保存 ' + clock(saved) : '还没写过', saved ? 'ok' : '');
        var draft = readDraft(period, symbol);
        if (draft !== null && draft !== serverBody) {
          restore.hidden = false;       /* 让用户自己决定，不自动套用 */
        }
      })
      .catch(function () {
        setStatus('读不到已保存的正文（网络？）', 'bad');
      });

    drawer.hidden = false;
    document.body.classList.add('note-open');
    body.focus();
    try { body.setSelectionRange(body.value.length, body.value.length); } catch (e) { /* 未聚焦 */ }
  }

  function close() {
    if (dirty) {
      clearTimeout(saveTimer);
      saveNow();
    }
    drawer.hidden = true;
    document.body.classList.remove('note-open');
    cur = null;
  }

  /* ---------------------------------------------------------------- 事件 */

  document.addEventListener('click', function (e) {
    var btn = e.target.closest && e.target.closest('.note-btn');
    if (btn) {
      var row = btn.closest('tr');
      open(row.dataset.period, row.dataset.symbol, row.dataset.name,
           btn.dataset.pdf || '', btn.dataset.path || '');
      return;
    }

    var copy = e.target.closest && e.target.closest('.pdf-copy');
    if (copy) {
      copyPath(copy.dataset.path, copy);
      return;
    }
  });

  body.addEventListener('input', function () {
    chars.textContent = String(body.value.length);
    markDirty();
    scheduleDraft();
    scheduleSave();
  });

  /* 光标离开输入框就立刻存一次：读财报时人常常"写完一段就去翻 PDF"，
     这 1.5 秒的窗口里断网的概率不高，但没必要赌。 */
  body.addEventListener('blur', function () {
    if (dirty) {
      clearTimeout(saveTimer);
      saveNow();
    }
  });

  $('#note-close').addEventListener('click', close);
  $('#note-flush').addEventListener('click', function () {
    clearTimeout(saveTimer);
    saveNow();
  });
  copyBtn.addEventListener('click', function () { copyPath(copyBtn.dataset.path, copyBtn); });

  $('#note-restore-yes').addEventListener('click', function () {
    if (!cur) { return; }
    var draft = readDraft(cur.period, cur.symbol) || '';
    body.value = draft;
    chars.textContent = String(draft.length);
    restore.hidden = true;
    markDirty();
    scheduleSave();
  });
  $('#note-restore-no').addEventListener('click', function () {
    if (cur) { clearDraft(cur.period, cur.symbol); }
    restore.hidden = true;
  });

  document.addEventListener('keydown', function (e) {
    if (e.key === 'Escape' && !drawer.hidden) { close(); }
    /* Ctrl/Cmd+S：浏览器那个"保存网页"在这里没有意义，顺手接管成"立刻存笔记" */
    if ((e.ctrlKey || e.metaKey) && e.key === 's' && !drawer.hidden) {
      e.preventDefault();
      clearTimeout(saveTimer);
      saveNow();
    }
  });

  window.addEventListener('online', function () {
    if (dirty) { saveNow(); }
  });

  window.addEventListener('beforeunload', function (e) {
    if (!dirty) { return; }
    writeDraft();                        /* 关页面前落一份草稿，再提示一句 */
    if (saveTimer) { clearTimeout(saveTimer); saveNow(); }
    e.preventDefault();
    e.returnValue = '笔记还没保存完，确定离开？';
    return e.returnValue;
  });

  function copyPath(path, btn) {
    if (!path) { return; }
    var done = function () {
      var old = btn.textContent;
      btn.textContent = '已复制';
      btn.classList.add('done');
      setTimeout(function () {
        btn.textContent = old;
        btn.classList.remove('done');
      }, 1200);
    };
    if (navigator.clipboard && navigator.clipboard.writeText) {
      navigator.clipboard.writeText(path).then(done, function () { fallback(path, done); });
    } else {
      fallback(path, done);
    }
  }

  function fallback(path, done) {
    /* 非 https / 老浏览器没有 clipboard API：一个临时 textarea 也能复制 */
    var ta = document.createElement('textarea');
    ta.value = path;
    ta.style.position = 'fixed';
    ta.style.opacity = '0';
    document.body.appendChild(ta);
    ta.select();
    try { document.execCommand('copy'); done(); } catch (e) { /* 复制不了就算了 */ }
    document.body.removeChild(ta);
  }
})();
