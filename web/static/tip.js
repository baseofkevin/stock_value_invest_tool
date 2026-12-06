/* 悬停看明细：把 `data-tip` 里的多行文字弹成一个气泡。
 *
 * 为什么自己画（不用原生 title）
 * -----------------------------
 * 这些胶囊都在 `.scroll` 滚动容器里的表格中。原生 title 的样式不可控、出现有
 * 约 1 秒延迟，长文本还会直接怼到窗口边上（一行的判定说明经常三四百字）。
 * 这里用**固定定位**的气泡：不受滚动容器裁剪，能换行、能滚动、能限宽。
 *
 * 为什么只挂一个监听
 * ------------------
 * 一屏最多三百个胶囊，每个都 addEventListener 是白花内存；用的是事件委托，
 * 整个页面只有一个气泡节点。
 *
 * 不挡鼠标：气泡 pointer-events:none，永远不会因为"鼠标移到气泡上"而闪。
 */
(function () {
  const SEL = '[data-tip]';
  const GAP = 10;        // 气泡与胶囊之间的缝
  const PAD = 12;        // 气泡离视口边缘的最小距离

  let box = null;
  let current = null;

  function ensure() {
    if (box) return box;
    box = document.createElement('div');
    box.className = 'sv-tip';
    box.setAttribute('role', 'tooltip');
    box.hidden = true;
    document.body.appendChild(box);
    return box;
  }

  function place(el) {
    const b = ensure();
    const r = el.getBoundingClientRect();
    const bw = b.offsetWidth;
    const bh = b.offsetHeight;
    // 横向：以胶囊为中心，左右都夹回视口内（靠边的列不会把气泡推出屏幕）
    let left = r.left + r.width / 2 - bw / 2;
    left = Math.max(PAD, Math.min(left, window.innerWidth - bw - PAD));
    // 纵向：优先摆在上面；上面塞不下就翻到下面；两边都塞不下就夹进视口
    let top = r.top - bh - GAP;
    let below = false;
    if (top < PAD) {
      top = r.bottom + GAP;
      below = true;
    }
    if (top + bh > window.innerHeight - PAD) {
      top = Math.max(PAD, window.innerHeight - bh - PAD);
      below = false;
    }
    b.style.left = left + 'px';
    b.style.top = top + 'px';
    b.classList.toggle('below', below);
  }

  function show(el) {
    const text = el.getAttribute('data-tip');
    if (!text || !text.trim()) return;
    current = el;
    const b = ensure();
    b.textContent = text;              // textContent：不解析 HTML，提示里没有标签
    b.hidden = false;
    b.style.visibility = 'hidden';     // 先量尺寸再定位，避免第一帧闪到别处
    place(el);
    b.style.visibility = 'visible';
  }

  function hide() {
    current = null;
    if (box) box.hidden = true;
  }

  const owner = (node) => (node && node.closest ? node.closest(SEL) : null);

  document.addEventListener('mouseover', (e) => {
    const el = owner(e.target);
    if (el) {
      if (el !== current) show(el);
    } else {
      hide();
    }
  });

  document.addEventListener('mouseout', (e) => {
    const el = owner(e.target);
    if (!el || el !== current) return;
    // 在同一个单元格里从子元素移到父元素时也会触发 mouseout，别当成离开
    if (e.relatedTarget && el.contains(e.relatedTarget)) return;
    hide();
  });

  // 滚动 / 改窗口大小：位置是算死的，滚走以后气泡会飘在半空
  window.addEventListener('scroll', hide, true);
  window.addEventListener('resize', hide);
  document.addEventListener('keydown', (e) => {
    if (e.key === 'Escape') hide();
  });

  // 键盘可达：单元格加了 tabindex 就能用 Tab 走到、用 focus 出提示
  document.addEventListener('focusin', (e) => {
    const el = owner(e.target);
    if (el) show(el); else hide();
  });
  document.addEventListener('focusout', hide);
})();
