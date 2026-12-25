/* 读财报的笔记：鼠标停在笔记格上，直接把已保存的正文弹出来。
 *
 * 为什么不塞进首屏
 * ---------------
 * 名单一屏几百行，正文上限 20 万字符；全塞进 HTML 就是几 MB，而且点开抽屉
 * 之前多数人根本不会看。这里沿用抽屉那条 `GET /growth/note`，只在悬停时取，
 * 取到后在页面里按 (period, symbol) 记一份内存缓存。
 *
 * 气泡和 `tip.js` 共用 `.sv-tip` 的外观，但笔记要能滚动读长文，所以
 * `.note-tip` 单独允许鼠标进入；离开笔记格后留一小段宽限，别让鼠标跨过
 * 间隙时提前把气泡收掉。气泡优先放在笔记列外侧（与整列按钮横向隔开），
 * 不挡住任何一行的笔记按钮。保存/传图后 `growth-note.js` 会发
 * `sng:note-changed`，这里收到就丢掉对应缓存，下次悬停读到的是最新正文。
 */
(function () {
  'use strict';

  var HOVER_DELAY = 140;   /* 扫过整屏时不至于每行都发请求 */
  var HIDE_DELAY = 220;    /* 从笔记格挪到气泡上的缓冲 */
  var GAP = 10;
  var PAD = 12;

  var cache = Object.create(null);      /* key -> {body, images, updated_at} */
  var inflight = Object.create(null);   /* key -> Promise，防同一条并发 GET */
  var currentCell = null;
  var currentToken = 0;
  var showTimer = null;
  var hideTimer = null;

  var box = null;
  var headEl = null;
  var bodyEl = null;
  var footEl = null;

  function keyOf(period, symbol) { return period + '\u0000' + symbol; }

  function ensure() {
    if (box) { return box; }
    box = document.createElement('div');
    box.className = 'sv-tip note-tip';
    box.setAttribute('role', 'tooltip');
    box.hidden = true;
    headEl = document.createElement('div');
    headEl.className = 'note-tip-head';
    bodyEl = document.createElement('div');
    bodyEl.className = 'note-tip-body';
    footEl = document.createElement('div');
    footEl.className = 'note-tip-foot';
    box.appendChild(headEl);
    box.appendChild(bodyEl);
    box.appendChild(footEl);
    document.body.appendChild(box);
    return box;
  }

  function clock(iso) {
    if (!iso) { return ''; }
    var d = new Date(iso);
    if (isNaN(d.getTime())) { return iso; }
    var p = function (n) { return (n < 10 ? '0' : '') + n; };
    return d.getFullYear() + '-' + p(d.getMonth() + 1) + '-' + p(d.getDate()) +
      ' ' + p(d.getHours()) + ':' + p(d.getMinutes());
  }

  function place(cell) {
    var b = ensure();
    var r = cell.getBoundingClientRect();
    /* 内联尺寸只影响这一次显示，换一条笔记时先还原成 CSS 上限。 */
    b.style.maxHeight = '';
    b.style.maxWidth = '';
    /* 量尺寸前先把上一次的 left/top 归位：fixed 元素的自动宽度会受 left 约束，
       留着上一行那个已越出视口的 left，会把气泡压成一条窄缝。 */
    b.style.left = PAD + 'px';
    b.style.top = PAD + 'px';
    var leftSpace = r.left - GAP - PAD;
    var rightSpace = window.innerWidth - PAD - (r.right + GAP);
    var useLeft = leftSpace >= rightSpace;
    var sideSpace = useLeft ? leftSpace : rightSpace;

    /* 先放笔记列外侧：横向与这一列的按钮隔开，上方/下方相邻行的按钮也不会
       被盖住。空间够时保留完整宽度，不够时收窄让正文换行。 */
    if (sideSpace >= 120) {
      b.style.maxWidth = Math.min(540, Math.floor(sideSpace)) + 'px';
      var bw = b.offsetWidth;
      var bh = b.offsetHeight;
      b.style.left = (useLeft ? r.left - GAP - bw : r.right + GAP) + 'px';
      b.style.top = Math.max(PAD, Math.min(r.top + r.height / 2 - bh / 2,
                                           window.innerHeight - bh - PAD)) + 'px';
      b.classList.remove('below');
      return;
    }

    /* 极窄视口两侧都放不下：退回上下方，并把高度压进剩余空间，
       位置仍停在当前笔记格之外，不跨过按钮。 */
    var bw = b.offsetWidth;
    var bh = b.offsetHeight;
    var above = r.top - GAP - PAD;
    var belowRoom = window.innerHeight - PAD - (r.bottom + GAP);
    var useAbove = above >= belowRoom;
    var room = useAbove ? above : belowRoom;
    if (room < bh) {
      b.style.maxHeight = Math.max(0, Math.floor(room)) + 'px';
      bh = b.offsetHeight;
    }
    b.style.left = Math.max(PAD, Math.min(r.left + r.width / 2 - bw / 2,
                                          window.innerWidth - bw - PAD)) + 'px';
    b.style.top = (useAbove ? r.top - bh - GAP : r.bottom + GAP) + 'px';
    b.classList.toggle('below', !useAbove);
  }

  function fill(name, period, data, loading) {
    var text = (data && data.body) || '';
    var images = (data && data.images) || [];
    headEl.textContent = (name || '—') + ' · ' + period;
    if (loading) {
      bodyEl.textContent = '读取笔记…';
      footEl.textContent = '';
      return;
    }
    if (text) {
      bodyEl.textContent = text;
    } else {
      bodyEl.textContent = images.length ? '（这篇笔记没有文字，只有附图）' : '还没写过笔记';
    }
    var bits = [];
    if (images.length) { bits.push('另有 ' + images.length + ' 张附图'); }
    if (data && data.updated_at) { bits.push('上次保存 ' + clock(data.updated_at)); }
    bits.push('点击笔记可打开抽屉');
    footEl.textContent = bits.join(' · ');
  }

  function show(cell, token, period, symbol, name) {
    var key = keyOf(period, symbol);
    var b = ensure();
    var cached = cache[key];
    if (cached) {
      fill(name, period, cached, false);
      b.hidden = false;
      place(cell);
      return;
    }

    fill(name, period, null, true);
    b.hidden = false;
    place(cell);

    var req = inflight[key];
    if (!req) {
      req = fetch('/growth/note?period=' + encodeURIComponent(period) +
                  '&symbol=' + encodeURIComponent(symbol))
        .then(function (resp) {
          if (!resp.ok) { throw new Error('HTTP ' + resp.status); }
          return resp.json();
        })
        .then(function (data) {
          cache[key] = data || {};
          delete inflight[key];
          return cache[key];
        });
      req.catch(function () { delete inflight[key]; });
      inflight[key] = req;
    }

    req.then(function (data) {
      if (token !== currentToken || currentCell !== cell) { return; }
      fill(name, period, data, false);
      place(cell);
    }).catch(function () {
      if (token !== currentToken || currentCell !== cell) { return; }
      headEl.textContent = (name || '—') + ' · ' + period;
      bodyEl.textContent = '读不到笔记（网络？）';
      footEl.textContent = '点击笔记可打开抽屉';
      place(cell);
    });
  }

  function hide() {
    clearTimeout(showTimer);
    showTimer = null;
    clearTimeout(hideTimer);
    hideTimer = null;
    currentCell = null;
    currentToken += 1;
    if (box) { box.hidden = true; }
  }

  function cancelHide() {
    clearTimeout(hideTimer);
    hideTimer = null;
  }

  function scheduleHide() {
    cancelHide();
    hideTimer = setTimeout(hide, HIDE_DELAY);
  }

  function enter(cell) {
    if (cell === currentCell) { return; }
    clearTimeout(showTimer);
    clearTimeout(hideTimer);
    hideTimer = null;
    currentCell = cell;
    var token = ++currentToken;
    if (box) { box.hidden = true; }

    showTimer = setTimeout(function () {
      showTimer = null;
      if (token !== currentToken || currentCell !== cell) { return; }
      /* 报告期 / 代码 / 名称挂在行 `<tr>` 上（/review 与 /growth 同一种挂法），
         笔记格本身只有 `.note-cell` 这个钩子。 */
      var row = cell.closest('tr');
      var period = (row && row.dataset.period) || '';
      var symbol = (row && row.dataset.symbol) || '';
      var name = (row && row.dataset.name) || symbol;
      if (!period || !symbol) { return; }
      show(cell, token, period, symbol, name);
    }, HOVER_DELAY);
  }

  function cellOf(node) {
    var cell = node && node.closest ? node.closest('.note-cell') : null;
    if (!cell) { return null; }
    return cell.querySelector('.note-btn') ? cell : null;
  }

  /* 原生 title 会在悬停约 1 秒后冒出来，和这里的气泡叠在一起；
     第一次悬停时把它收起来，提示里已经带了同样的保存时间。 */
  function dropTitle(cell) {
    var btn = cell && cell.querySelector('.note-btn');
    if (btn && btn.hasAttribute('title')) { btn.removeAttribute('title'); }
  }

  document.addEventListener('mouseover', function (e) {
    var cell = cellOf(e.target);
    if (cell) {
      cancelHide();
      dropTitle(cell);
      enter(cell);
      return;
    }
    var inTip = e.target && e.target.closest && e.target.closest('.note-tip');
    if (inTip) {
      cancelHide();
      return;
    }
    if (currentCell) { scheduleHide(); }
  });

  window.addEventListener('scroll', hide, true);
  window.addEventListener('resize', hide);
  document.addEventListener('keydown', function (e) {
    if (e.key === 'Escape') { hide(); }
  });

  /* 点笔记是去开抽屉，先收掉悬停气泡；键盘 Tab 到按钮也复用同一份提示。 */
  document.addEventListener('click', function (e) {
    if (e.target && e.target.closest && e.target.closest('.note-btn')) { hide(); }
  });
  document.addEventListener('focusin', function (e) {
    var cell = cellOf(e.target);
    if (!cell) { return; }
    cancelHide();
    dropTitle(cell);
    enter(cell);
  });
  document.addEventListener('focusout', function (e) {
    if (cellOf(e.target)) { scheduleHide(); }
  });

  /* growth-note.js 保存正文 / 增删附图后通知；这里只丢缓存，不主动去改气泡。 */
  document.addEventListener('sng:note-changed', function (e) {
    var d = (e && e.detail) || {};
    if (d.period && d.symbol) {
      delete cache[keyOf(d.period, d.symbol)];
    }
  });
})();
