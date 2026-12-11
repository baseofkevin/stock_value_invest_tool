/* 长表「按名称定位」：把选中的股票滚到滚动容器可见区域。
 *
 * 表格本身由服务端渲染（`_stock_jump.html` 生成 <select data-stock-jump>），
 * 这里做两件事：
 *   1. 下拉选一只 → 找到目标容器和 `tr[data-symbol]`，滚过去并闪一下；
 *   2. 页面带 `data-focus-symbol`（从 `/growth` 的名字点过来）→ 加载完
 *      自动定位那一行，并把整张表滚进视口。
 *
 * 不缓存行位置：浏览器缩放、列换行、窗口变宽都会改变行高，现算才不会偏。
 */
(function () {
  "use strict";

  function jumpToRow(box, row) {
    var head = box.querySelector("thead");
    var sticky = head ? head.getBoundingClientRect().height : 0;
    var boxRect = box.getBoundingClientRect();
    var rowRect = row.getBoundingClientRect();
    var top = box.scrollTop + (rowRect.top - boxRect.top) - sticky - 4;

    /* 直接跳，不做平滑动画：几百行时 smooth 要滚一两秒，反而耽误事。 */
    box.scrollTop = Math.max(0, top);

    row.classList.add("jump-hit");
    window.setTimeout(function () { row.classList.remove("jump-hit"); }, 1800);
  }

  function jump(select) {
    var id = select.getAttribute("data-stock-jump");
    var box = id && document.getElementById(id);
    if (!box) return;

    select.addEventListener("change", function () {
      var code = select.value;
      if (!code) return;
      var row = box.querySelector('tr[data-symbol="' + code + '"]');
      if (!row) return;

      jumpToRow(box, row);

      /* 回到占位项：手动滚走后再选同一只，change 还能再触发一次。 */
      select.value = "";
    });
  }

  function focus(box) {
    var code = box.getAttribute("data-focus-symbol");
    if (!code) return;
    var row = box.querySelector('tr[data-symbol="' + code + '"]');
    if (!row) return;

    /* 先把七行高的表本身滚到屏幕中间，再在表内把目标行顶到表头下方。
       顺序别反：scrollIntoView 只动页面，jumpToRow 只动容器内部。 */
    box.scrollIntoView({ block: "center" });
    jumpToRow(box, row);
  }

  function init() {
    var all = document.querySelectorAll("select[data-stock-jump]");
    for (var i = 0; i < all.length; i++) jump(all[i]);

    var focused = document.querySelectorAll("[data-focus-symbol]");
    for (var j = 0; j < focused.length; j++) focus(focused[j]);
  }

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", init);
  } else {
    init();
  }
})();
