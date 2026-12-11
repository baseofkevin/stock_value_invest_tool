/* 首页批次表：每批「这批显示的行业重点」的保存。
 *
 * 为什么不是纯表单提交
 * --------------------
 * 这一列每批一条、一页最多五十来条。每改一条就整页 302 回首页，
 * 滚动位置、A股大势那张表、市值过滤开关的状态全丢；写一句行业重点
 * 不该付这个代价。所以走一条 JSON POST，只动这一格。
 *
 * 什么时候写
 * ----------
 *   1. 光标离开文本框（focusout）——最常见，写完就翻别的批次；
 *   2. 点「保存」——给"我改完了"一个明确入口；
 *   3. Ctrl/Cmd+Enter——键盘不离开文本框。
 *
 * 正文为空 = 清空这一批的重点（服务端删行），页面回到 placeholder。
 */
(function () {
  'use strict';

  function clock(iso) {
    if (!iso) { return '—'; }
    var d = new Date(iso);
    if (isNaN(d.getTime())) { return iso; }
    var p = function (n) { return (n < 10 ? '0' : '') + n; };
    return p(d.getHours()) + ':' + p(d.getMinutes()) + ':' + p(d.getSeconds());
  }

  function status(el) {
    return el.closest('.batch-note-cell').querySelector('.batch-note-status');
  }

  function setStatus(el, text, tone) {
    var s = status(el);
    if (!s) { return; }
    s.textContent = text || '';
    s.className = 'batch-note-status' + (tone ? ' ' + tone : '');
  }

  function save(el) {
    if (!el || !el.dataset.date) { return; }
    if (el.dataset.busy === '1') {
      el.dataset.pending = '1';       /* 回来后再存一次（保存期间又改了） */
      return;
    }
    var body = el.value;
    var date = el.dataset.date;
    var btn = el.closest('.batch-note-cell').querySelector('.batch-note-save');
    el.dataset.busy = '1';
    if (btn) { btn.disabled = true; }
    setStatus(el, '保存中…', 'warn');

    fetch('/batch/note', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ date: date, body: body }),
      keepalive: true          /* 点完就跳走时，别让浏览器把请求掐掉 */
    }).then(function (resp) {
      return resp.json().catch(function () {
        throw new Error('HTTP ' + resp.status);
      });
    }).then(function (data) {
      if (!data || data.ok !== true) {
        throw new Error((data && data.error) || '保存失败');
      }
      if (el.value === body) {
        el.dataset.dirty = '';
        setStatus(el, data.updated_at ? '已保存 ' + clock(data.updated_at)
                                      : '已清空', '');
      } else {
        /* 保存期间又输入了：这次存的是旧的，别把"已保存"盖在新内容上 */
        el.dataset.dirty = '1';
        setStatus(el, '还有未保存的修改…', 'warn');
      }
    }).catch(function (err) {
      el.dataset.dirty = '1';
      setStatus(el, '保存失败：' + err.message, 'bad');
    }).then(function () {
      el.dataset.busy = '';
      if (btn) { btn.disabled = false; }
      if (el.dataset.pending === '1') {
        el.dataset.pending = '';
        save(el);
      }
    });
  }

  document.addEventListener('input', function (e) {
    var el = e.target.closest && e.target.closest('.batch-note');
    if (!el) { return; }
    el.dataset.dirty = '1';
    setStatus(el, '未保存…', 'warn');
  });

  document.addEventListener('focusout', function (e) {
    var el = e.target.closest && e.target.closest('.batch-note');
    if (!el) { return; }
    /* 点「保存」也会先触发 focusout；别在同一次操作里发两遍 */
    var to = e.relatedTarget;
    if (to && to.closest && to.closest('.batch-note-save')) { return; }
    if (el.dataset.dirty === '1') { save(el); }
  });

  document.addEventListener('click', function (e) {
    var btn = e.target.closest && e.target.closest('.batch-note-save');
    if (!btn) { return; }
    var el = btn.closest('.batch-note-cell').querySelector('.batch-note');
    if (el) { save(el); }
  });

  document.addEventListener('keydown', function (e) {
    if (!(e.ctrlKey || e.metaKey) || e.key !== 'Enter') { return; }
    var el = e.target.closest && e.target.closest('.batch-note');
    if (!el) { return; }
    e.preventDefault();
    save(el);
  });
})();
