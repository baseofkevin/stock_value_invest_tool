/* 读财报笔记：抽屉 + 实时保存。
 *
 * 为什么是"自动保存"而不是"保存按钮"
 * ----------------------------------
 * 读财报是一边分析一边写的过程，中途断网、切窗口、笔记本没电都发生过。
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
 *
 * 附图（2026-12-13 加）走另一条通道：选文件 / 粘贴截图 / 拖进抽屉都**立刻上传**
 * （图片不是逐字敲出来的，没什么可 debounce 的），成功后只重画缩略图，不碰正文的
 * 保存状态；删图同理。单张大小与条数上限由服务端注入（`data-image-*`），
 * 前端只做提前提示，最终仍由 `store.add_image()` 说了算。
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

  var imageWrap = $('#note-images-wrap');
  var imageList = $('#note-images');
  var imageInput = $('#note-image-input');
  var imageAdd = $('#note-image-add');
  var imageStatus = $('#note-image-status');

  var cur = null;             /* {period, symbol, name} —— 抽屉此刻在写谁 */
  var serverBody = '';        /* 服务端最后一次确认的正文（用来判断草稿是否有差异） */
  var dirty = false;          /* 有内容还没落到库 */
  var saving = false;
  var saveTimer = null;
  var draftTimer = null;
  var retryTimer = null;
  var retryCount = 0;

  var images = [];            /* 当前这条笔记的附图 [{id, name, mime, bytes}] */
  var uploading = 0;          /* 正在传的张数（并发的，用来提前挡条数） */
  var openToken = 0;          /* 抽屉打开序号：慢网下先发的 GET 回来晚了不能覆盖后一位 */
  var imageMax = parseInt(drawer.dataset.imageMax, 10) || 12;
  var imageMaxBytes = parseInt(drawer.dataset.imageBytes, 10) || 0;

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
      syncRowBadge(payload.period, payload.symbol, (payload.body || '').length,
                   (cur && cur.period === payload.period &&
                    cur.symbol === payload.symbol) ? images.length : undefined);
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

  /* 按钮上的字。**与 `web/app.py: _note_badge()` 同一句话**：保存/传图后不刷页面
     也得跟着变，而首屏那份是服务端渲染的，两处只能各写一遍——改一边记得改另一边。 */
  function badgeText(n, m) {
    if (!n && !m) { return '写笔记'; }
    if (n && m) { return '已写 ' + n + ' 字 · ' + m + ' 图'; }
    return n ? '已写 ' + n + ' 字' : m + ' 张图';
  }

  /* 表格里那颗按钮的字（"写笔记" ↔ "已写 N 字 · M 图"），保存/传图后立刻跟上，
     不用刷页面。`m` 不传时保留按钮上原来的图片数（正文保存不该把图数抹成 0）。 */
  function syncRowBadge(period, symbol, n, m) {
    /* 悬停提示（note-tip.js）按 (period, symbol) 缓存正文与附图数；
       这里刚改过就通知它丢掉旧缓存，下次悬停取到的是最新内容。 */
    if (typeof CustomEvent === 'function') {
      document.dispatchEvent(new CustomEvent('sng:note-changed', {
        detail: { period: period, symbol: symbol }
      }));
    }
    var row = document.querySelector(
      'tr[data-period="' + period + '"][data-symbol="' + symbol + '"]');
    if (!row) { return; }
    var btn = row.querySelector('.note-btn');
    if (!btn) { return; }
    if (n === undefined) { n = parseInt(btn.dataset.chars, 10) || 0; }
    if (m === undefined) { m = parseInt(btn.dataset.images, 10) || 0; }
    btn.textContent = badgeText(n, m);
    btn.classList.toggle('has', n > 0 || m > 0);
    btn.dataset.chars = String(n);
    btn.dataset.images = String(m);
  }

  /* ---------------------------------------------------------------- 附图 */

  function imageUrl(id) {
    return '/growth/note/image/' + encodeURIComponent(id);
  }

  function sizeText(bytes) {
    if (!bytes) { return '0 B'; }
    if (bytes < 1024) { return bytes + ' B'; }
    if (bytes < 1024 * 1024) { return Math.round(bytes / 1024) + ' KB'; }
    return (bytes / 1024 / 1024).toFixed(1) + ' MB';
  }

  function setImageStatus(text, tone) {
    imageStatus.textContent = text || '';
    imageStatus.className = 'note-image-status' + (tone ? ' ' + tone : '');
  }

  function syncImageAdd() {
    imageAdd.classList.toggle('off', images.length >= imageMax);
    imageAdd.title = images.length >= imageMax
      ? '一条笔记最多 ' + imageMax + ' 张图，先删一张'
      : '选一张或多张图片；也可以直接把截图粘贴到笔记里';
  }

  /* 缩略图整体重画。服务端 POST 回来的是**整条列表**（不是"又加了一张"），
     所以这里不自己维护序号，拿到什么画什么。 */
  function renderImages() {
    imageList.textContent = '';
    images.forEach(function (img) {
      var box = document.createElement('div');
      box.className = 'note-image';
      var link = document.createElement('a');
      link.href = imageUrl(img.id);
      link.target = '_blank';
      link.rel = 'noopener';
      link.title = (img.name || '图片') + (img.bytes ? '（' + sizeText(img.bytes) + '）' : '');
      var pic = document.createElement('img');
      pic.src = imageUrl(img.id);
      pic.alt = img.name || '笔记附图';
      pic.loading = 'lazy';
      link.appendChild(pic);
      box.appendChild(link);

      var del = document.createElement('button');
      del.type = 'button';
      del.className = 'note-image-del';
      del.textContent = '×';
      del.title = '删除这张图片';
      del.addEventListener('click', function () { removeImage(img); });
      box.appendChild(del);

      imageList.appendChild(box);
    });
    syncImageAdd();
  }

  function removeImage(img) {
    if (!cur) { return; }
    if (!window.confirm('删除这张图片？删了就找不回来。')) { return; }
    var target = { period: cur.period, symbol: cur.symbol };
    fetch(imageUrl(img.id) + '/delete', { method: 'POST' })
      .then(function (resp) {
        return resp.json().catch(function () {
          return { ok: false, error: 'HTTP ' + resp.status };
        });
      })
      .then(function (data) {
        if (!data || data.ok !== true) {
          throw new Error((data && data.error) || '删除失败');
        }
        if (!cur || cur.period !== target.period || cur.symbol !== target.symbol) { return; }
        images = images.filter(function (x) { return x.id !== img.id; });
        renderImages();
        syncRowBadge(target.period, target.symbol, body.value.length, images.length);
        setImageStatus('已删除', '');
      })
      .catch(function (err) {
        setImageStatus('删除失败：' + err.message, 'bad');
      });
  }

  /* 上传一张。成功时用服务端返回的完整列表覆盖本地——这样两个标签页同时传图
     也不会各算各的。 */
  function uploadOne(file) {
    if (!cur) { return; }
    var target = { period: cur.period, symbol: cur.symbol };
    if (imageMaxBytes && file.size > imageMaxBytes) {
      setImageStatus('「' + (file.name || '截图') + '」太大（' + sizeText(file.size) +
                     '），单张上限 ' + sizeText(imageMaxBytes), 'bad');
      return;
    }
    var settled = false;
    function settle() {
      if (settled) { return; }
      settled = true;
      uploading = Math.max(0, uploading - 1);
      syncImageAdd();
    }
    uploading += 1;
    syncImageAdd();
    setImageStatus('上传中… ' + (file.name || '截图'), 'busy');

    var form = new FormData();
    form.append('period', target.period);
    form.append('symbol', target.symbol);
    form.append('image', file, file.name || 'screenshot.png');

    fetch('/growth/note/image', { method: 'POST', body: form })
      .then(function (resp) {
        return resp.json().catch(function () {
          return { ok: false, error: 'HTTP ' + resp.status };
        });
      })
      .then(function (data) {
        settle();
        if (!data || data.ok !== true) {
          throw new Error((data && data.error) || '上传失败');
        }
        if (cur && cur.period === target.period && cur.symbol === target.symbol) {
          images = data.images || images;
          renderImages();
          syncRowBadge(target.period, target.symbol, body.value.length, images.length);
        } else {
          /* 人已经切到另一条笔记了：这一页不动，但表格里那一行的图数要跟上 */
          syncRowBadge(target.period, target.symbol, undefined,
                       (data.images || []).length);
        }
        setImageStatus('已添加 ' + ((data.image && data.image.name) || '图片'), 'ok');
      })
      .catch(function (err) {
        settle();
        setImageStatus('上传失败：' + err.message, 'bad');
      });
  }

  function uploadFiles(fileList) {
    if (!cur) { return; }
    var files = Array.prototype.slice.call(fileList || []).filter(function (f) {
      return f && (!f.type || f.type.indexOf('image/') === 0);
    });
    if (!files.length) {
      setImageStatus('只支持图片文件（PNG / JPEG / GIF / WebP）', 'bad');
      return;
    }
    var room = imageMax - images.length - uploading;
    if (room <= 0) {
      setImageStatus('一条笔记最多 ' + imageMax + ' 张图，先删一张', 'bad');
      return;
    }
    if (files.length > room) {
      files = files.slice(0, room);
      setImageStatus('一条笔记最多 ' + imageMax + ' 张，只传前 ' + files.length + ' 张', 'warn');
    }
    files.forEach(uploadOne);
  }

  /* 粘贴截图：`clipboardData.items` 里 kind=file 的那些才是图；
     纯文本粘贴不拦（人可能就是要把一段文字贴进笔记）。 */
  function clipboardImages(e) {
    var items = (e.clipboardData && e.clipboardData.items) || [];
    var out = [];
    for (var i = 0; i < items.length; i++) {
      if (items[i].kind === 'file' && items[i].type &&
          items[i].type.indexOf('image/') === 0) {
        var file = items[i].getAsFile();
        if (file) { out.push(file); }
      }
    }
    return out;
  }

  /* ---------------------------------------------------------------- 抽屉 */

  function open(period, symbol, name) {
    if (cur && (cur.period !== period || cur.symbol !== symbol) && dirty) {
      clearTimeout(saveTimer);
      saveNow();                        /* 换人之前把上一位的存掉 */
    }
    var token = ++openToken;
    cur = { period: period, symbol: symbol, name: name };
    serverBody = '';
    dirty = false;
    retryCount = 0;
    images = [];
    renderImages();
    setImageStatus('', '');
    body.value = '';
    chars.textContent = '0';
    nameEl.textContent = name || symbol;
    meta.textContent = '报告期末 ' + period;
    restore.hidden = true;
    setStatus('读取中…', 'busy');

    fetch('/growth/note?period=' + encodeURIComponent(period) +
          '&symbol=' + encodeURIComponent(symbol))
      .then(function (r) { return r.json(); })
      .then(function (data) {
        if (token !== openToken) { return; }      /* 人已经点到下一位了 */
        serverBody = (data && data.body) || '';
        body.value = serverBody;
        chars.textContent = String(body.value.length);
        images = (data && data.images) || [];
        renderImages();
        var saved = data && data.updated_at;
        setStatus(saved ? '已保存 ' + clock(saved) : '还没写过', saved ? 'ok' : '');
        var draft = readDraft(period, symbol);
        if (draft !== null && draft !== serverBody) {
          restore.hidden = false;       /* 让用户自己决定，不自动套用 */
        }
      })
      .catch(function () {
        if (token !== openToken) { return; }
        setStatus('读不到已保存的正文（网络？）', 'bad');
        setImageStatus('读不到附图（网络？）', 'bad');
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
    openToken += 1;                    /* 关掉后回来的 GET 不要再改页面 */
    cur = null;
  }

  /* ---------------------------------------------------------------- 事件 */

  document.addEventListener('click', function (e) {
    var btn = e.target.closest && e.target.closest('.note-btn');
    if (btn) {
      var row = btn.closest('tr');
      open(row.dataset.period, row.dataset.symbol, row.dataset.name);
      return;
    }
  });

  body.addEventListener('input', function () {
    chars.textContent = String(body.value.length);
    markDirty();
    scheduleDraft();
    scheduleSave();
  });

  /* 光标离开输入框就立刻存一次：读财报时人常常"写完一段就去翻别处"，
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

  /* 附图入口：选文件、粘贴、拖进来。三个入口最后都走 uploadFiles()。 */
  imageInput.addEventListener('change', function () {
    uploadFiles(imageInput.files);
    imageInput.value = '';               /* 清空，同一张图再选一次也能触发 change */
  });

  drawer.addEventListener('paste', function (e) {
    var files = clipboardImages(e);
    if (!files.length) { return; }       /* 纯文字照常贴进 textarea */
    e.preventDefault();
    uploadFiles(files);
  });

  function hasFiles(e) {
    var types = (e.dataTransfer && e.dataTransfer.types) || [];
    for (var i = 0; i < types.length; i++) {
      if (types[i] === 'Files') { return true; }
    }
    return false;
  }

  drawer.addEventListener('dragover', function (e) {
    if (!hasFiles(e)) { return; }
    e.preventDefault();
    imageWrap.classList.add('drag');
  });
  drawer.addEventListener('dragleave', function (e) {
    if (!hasFiles(e)) { return; }
    imageWrap.classList.remove('drag');
  });
  drawer.addEventListener('drop', function (e) {
    if (!hasFiles(e)) { return; }
    e.preventDefault();
    imageWrap.classList.remove('drag');
    uploadFiles(e.dataTransfer.files);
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
    if (!dirty && !uploading) { return; }
    if (dirty) {
      writeDraft();                      /* 关页面前落一份草稿，再提示一句 */
      if (saveTimer) { clearTimeout(saveTimer); saveNow(); }
    }
    e.preventDefault();
    e.returnValue = uploading ? '图片还在上传，确定离开？' : '笔记还没保存完，确定离开？';
    return e.returnValue;
  });

})();
