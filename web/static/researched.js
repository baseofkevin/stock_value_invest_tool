/* /growth 与 /review 全表共用的「研究」标记。
 *
 * 点一下 = 已研究，再点 = 取消；状态按**股票**存进 results.db.researched。
 * 不做乐观更新：等接口回来再翻按钮，写失败时按钮不会停在"已研究"上骗人。
 */
(function () {
  'use strict';

  function paint(btn, on) {
    btn.classList.toggle('on', !!on);
    btn.classList.remove('err');
    btn.dataset.on = on ? '1' : '0';
    btn.setAttribute('aria-pressed', on ? 'true' : 'false');
    btn.title = on ? '已研究，点一下取消' : '点一下标记为已研究';
    var text = btn.querySelector('.research-text');
    if (text) { text.textContent = on ? '已研究' : '标记'; }
  }

  document.addEventListener('click', function (e) {
    var btn = e.target.closest && e.target.closest('.research-btn');
    if (!btn || btn.dataset.busy === '1') { return; }
    var next = btn.dataset.on !== '1';
    btn.dataset.busy = '1';
    btn.disabled = true;
    btn.classList.remove('err');
    btn.title = next ? '正在标记…' : '正在取消…';

    fetch('/researched', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        symbol: btn.dataset.symbol,
        name: btn.dataset.name || '',
        on: next ? 1 : 0
      }),
      cache: 'no-store'
    }).then(function (resp) {
      return resp.json().catch(function () {
        throw new Error('HTTP ' + resp.status);
      });
    }).then(function (data) {
      if (!data || data.ok !== true) {
        throw new Error((data && data.error) || '保存失败');
      }
      paint(btn, data.researched);
    }).catch(function (err) {
      btn.classList.add('err');
      btn.title = '保存失败：' + err.message + '（再点一次重试）';
      var text = btn.querySelector('.research-text');
      if (text) { text.textContent = '重试'; }
    }).then(function () {
      btn.dataset.busy = '';
      btn.disabled = false;
    });
  });
})();
