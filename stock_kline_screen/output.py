"""CSV 行组装与终端摘要。

相对原版（`kline_screen/output.py`）的可见变化：

- 列表少一列「二级行业」（共享库没有申万二级，见 `params.RESULT_FIELDS`）；
- **不再产出 `result_<S>.json`**（2026-11-15 按要求删）：那份明细里的参数、
  剔除统计、逐股去向，终端摘要里已经打印了要看的部分。少一个文件就少一处
  "两边不一致"的可能——CSV 与 JSON 的名单必须同步排序、同步筛选，
  之前是同一个 `final` 列表喂两份产物，删掉 JSON 这层耦合就没了。
"""

from __future__ import annotations

from .rules import reason_label


def turn_star(rank):
    """换手分位的星级标记（只影响展示，不参与排序/裁决）。

    Q1（0 ≤ rank < 20）→ `***`，Q2（20 ≤ rank < 40）→ `**`，
    Q3（40 ≤ rank < 60）→ `*`；Q4/Q5 与分位为空（数据不足）→ 留空。
    """
    if rank is None:
        return ""
    if rank < 20:
        return "***"
    if rank < 40:
        return "**"
    if rank < 60:
        return "*"
    return ""


def r2(v):
    try:
        v = float(v)
    except (TypeError, ValueError):
        return ""
    return round(v, 2)


def print_summary(st):
    """终端摘要：剔除统计、行业分布、名单表与产物路径。"""
    final = st["final"]
    # 「候选池」= 全市场有价股票并集，**再剔掉金融/ST/退市整理/排除行业**。
    # 2026-12-03 删掉涨幅预筛后不再有"粗筛"这一步，叫「粗筛池」会让人以为这里还筛过涨幅。
    pre = st.get("prefilter") or {}
    if pre:
        labels = {"financial": "金融", "st": "ST/退市整理", "industry": "行业"}
        print("池前剔除：" + "，".join(
            f"{labels.get(k, k)} {v} 只" for k, v in sorted(pre.items())) + "\n")
    print(f"\n候选池 {st['pool_n']} 只（全市场有价，已剔金融/ST/退市/行业，无涨幅预筛）"
          f"→ 入选 {len(final)} 只\n")
    print("剔除明细（按原因聚合）：")
    for k, v in sorted(st["rej"].items(), key=lambda kv: -kv[1]):
        print(f"    {reason_label(k)}: {v}")
    if final:
        cnt = {}
        for x in final:
            k = x.get("sw1") or "未分类"
            cnt[k] = cnt.get(k, 0) + 1
        print("\n行业分布（上游一级口径，只展示、不参与裁决）：" + " ｜ ".join(
            f"{k} {v} 只"
            for k, v in sorted(cnt.items(), key=lambda kv: (-kv[1], kv[0]))))

        print(f"\n{'代码':10s}{'名称':9s}{'启动日':12s}{'距启动':>6s}"
              f"{'量能':>7s}{'换手%':>7s}{'池内分位':>7s}"
              f"{'距MA20':>8s}{'距MA60':>8s}"
              f"{'MA120斜率':>10s}{'标签':>6s}{'流通市值亿':>11s}")
        for x in final:
            t20 = f"{x['turn20']:7.2f}" if x.get("turn20") is not None else "      -"
            tr = (f"{x['turn20_rank']:7.1f}"
                  if x.get("turn20_rank") is not None else "      -")
            slope = (f"{x['ma120_slope']:10.2f}"
                     if x.get("ma120_slope") is not None else "         -")
            tag = ("  通过" if x.get("ma120_ok") else
                   ("  未过" if x.get("ma120_ok") is not None else "    -"))
            print(f"{x['code']:10s}{(x.get('name') or '')[:8]:9s}"
                  f"{x['d_star']:12s}{x['age']:6d}{x['vcross']:7.2f}"
                  f"{t20}{tr}"
                  f"{x['r20']:8.2f}{x['r60']:8.2f}{slope}{tag}"
                  f"{str(x.get('float_cap_yi') or '-'):>11s}")
    watch = st.get("watch") or []
    if watch:
        print(f"\n扩展观察池 {len(watch)} 只（旧规则不过、但 MA120 20日斜率≥-2%；"
              "已过其余闸门，不进主名单、不参与下游筛选）：")
        print(f"{'代码':10s}{'名称':9s}{'行业':9s}{'启动日':12s}{'距启动':>6s}"
              f"{'量能':>7s}{'MA120斜率':>10s}{'换手%':>7s}")
        for x in watch:
            slope = (f"{x['ma120_slope']:10.2f}"
                     if x.get("ma120_slope") is not None else "         -")
            t20 = f"{x['turn20']:7.2f}" if x.get("turn20") is not None else "      -"
            print(f"{x['code']:10s}{(x.get('name') or '')[:8]:9s}"
                  f"{(x.get('sw1') or '未分类')[:8]:9s}{x['d_star']:12s}"
                  f"{x['age']:6d}{x['vcross']:7.2f}{slope}{t20}")
    print("\n结果已写入 results.db（./run.py runweb 查看）")
