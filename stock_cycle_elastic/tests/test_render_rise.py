"""渲染测试：涨因拆解那一节拼出来的 HTML。

测的是"能不能被看板原样吐出来" —— 报告是独立文档（`/stock/<code>/report/cycle`
直接返回），所以这里盯四件事：

1. 十条泳道各有一个 canvas（少一条就是数据没进去）；
2. 数据块里的 `<` 必须转成 `\\u003c`，否则 JSON 里一个 `</script>` 就把页面截断；
3. 脚本只依赖看板里已有的 `/static/chart.umd.min.js`，不引 CDN 作为主路径；
4. 名字/代码走 `esc`，不接受原文拼进 HTML。
"""

import json
import re
import unittest

import tests.helpers  # noqa: F401  （注入 sys.path）
from cycle import render, rise


def payload_of(peaks=2, weeks=80):
    """造一份最小 payload（结构同 rise.build 的返回）。"""
    series = []
    for i in range(weeks):
        day = f"20{18 + i // 52}-{1 + (i % 52) // 4:02d}-{(i % 4) * 7 + 1:02d}"
        series.append({
            "d": day, "idx": 3000.0 + i, "px": 10.0 + i * 0.01,
            "rev": 1e9 + i * 1e7, "gm": 0.35 + i * 0.0005,
            "ded": 1e8 + i * 1e6, "cf": 1.1e8 + i * 1e6,
            "eps": 1.0 + i * 0.01,
            "pe": 20.0 + i * 0.1, "pb": 2.0 + i * 0.01, "ps": 2.0 + i * 0.01,
        })
    peak_list = [{
        "peak": series[40]["d"], "base": series[0]["d"], "weeks": 40,
        "total": 0.87, "revenue": 0.3, "margin": 0.2, "market": 0.1, "mood": 0.27,
        "share": 0.57, "basis": "扣非", "beta": 1.2, "verify": 0.9,
        "pe": 0.7, "pb": 0.5, "ps": 0.4, "cash": 0.6,
        "pe_base": 18.0, "pe_top": 40.0, "pb_base": 1.8, "pb_top": 3.1,
        "ps_base": 1.9, "ps_top": 3.4,
        "tier": "Ⅲ 估值先行", "tier_note": "业绩只给了一部分", "flags": ["现金未跟上"],
    } for _ in range(peaks)]
    return {"ok": True, "reason": "", "series": series, "peaks": peak_list,
            "meta": {"weeks": weeks, "start": series[0]["d"], "end": series[-1]["d"],
                     "fund_start": "2018-12-31", "gaps": []}}


class TestRenderRise(unittest.TestCase):
    def test_section_has_ten_canvases_and_tables(self):
        html = render.render_rise(payload_of(), "顺灏股份", "002565")
        self.assertEqual(html.count("<canvas>"), 10)
        self.assertEqual(html.count('class="rise8"'), 1)
        self.assertIn("判档", html)
        self.assertIn("兑现率", html)
        self.assertIn("Ⅲ 估值先行", html)
        self.assertIn("纵轴标最多 3 个参考刻度", html)

    def test_missing_gross_margin_lane_says_not_applicable(self):
        data = payload_of()
        for row in data["series"]:
            row["gm"] = None
        html = render.render_rise(data, "顺灏股份", "002565")
        self.assertIn("无营业成本，毛利率不适用", html)
        self.assertEqual(html.count("<canvas>"), 9)

    def test_json_block_is_script_safe(self):
        html = render.render_rise(payload_of(), "顺灏股份", "002565")
        block = re.search(r'<script type="application/json" class="rise8-data">(.*?)</script>',
                          html, re.S).group(1)
        self.assertNotIn("<", block)
        data = json.loads(block)
        self.assertEqual(len(data["lanes"]), 10)
        self.assertEqual(len(data["labels"]), 80)

    def test_each_lane_has_its_own_tinted_background(self):
        html = render.render_rise(payload_of(), "顺灏股份", "002565")
        tints = re.findall(r"background:(rgba\([^)]*\))", html)
        self.assertEqual(len(tints), 10)
        self.assertEqual(len(set(tints)), 10)      # 10 条泳道底色各不相同
        self.assertEqual(html.count("box-shadow:inset 3px 0 0 #"), 10)

    def test_uses_local_chartjs_first(self):
        html = render.render_rise(payload_of(), "顺灏股份", "002565")
        self.assertIn('/static/chart.umd.min.js', html)
        local = html.index('/static/chart.umd.min.js')
        cdn = html.find('cdn.jsdelivr.net')
        self.assertTrue(cdn == -1 or cdn > local)

    def test_sparse_lanes_connect_gaps(self):
        """营收/扣非/现金流/毛利率/EPS 都是换期才落点的稀疏列。

        毛利率和基本每股收益也走 `spanGaps`，否则中间全是 null，图上只剩孤立的
        末点，看着像没有画出来。
        """
        from cycle import rise_chart

        data = payload_of()
        lanes = {lane["key"]: lane for lane in rise_chart._data(data)["lanes"]}
        for key in rise_chart.SPARSE:
            self.assertTrue(lanes[key]["sparse"], key)
        self.assertFalse(lanes["pe"]["sparse"])
        html = render.render_rise(data, "顺灏股份", "002565")
        self.assertIn("spanGaps: lane.sparse", html)

    def test_log_lane_drops_non_positive_last_value(self):
        data = payload_of()
        data["series"][-1]["pe"] = -30.0        # 亏损期末：PE 负数
        from cycle import rise_chart

        lanes = {lane["key"]: lane for lane in rise_chart._data(data)["lanes"]}
        self.assertIsNone(lanes["pe"]["last"])
        self.assertIn(None, lanes["pe"]["data"][-1:])

    def test_not_ok_renders_explanation(self):
        html = render.render_rise({"ok": False, "reason": "估值序列不足 40 周"},
                                  "顺灏股份", "002565")
        self.assertIn("本节未生成", html)
        self.assertNotIn("<canvas>", html)
        self.assertIn("估值序列不足 40 周", html)

    def test_name_is_escaped(self):
        html = render.render_rise(payload_of(), "<script>x</script>", "000001")
        self.assertNotIn("<script>x</script>", html)
        self.assertIn("&lt;script&gt;", html)

    def test_summary_counts_only_decomposable_peaks(self):
        data = payload_of(peaks=1)
        data["peaks"][0]["share"] = None
        data["peaks"][0]["tier"] = "口径受限"
        text = rise.summary(data)
        self.assertIn("无法拆解", text)

    def test_robust_bounds_clip_extreme_and_keep_outlier(self):
        from cycle import rise_chart

        values = [float(i) for i in range(1, 101)] + [10000.0]
        low, high, outliers = rise_chart._bounds(values, 1)
        self.assertLess(high, 10000.0)
        self.assertGreater(low, -100.0)
        self.assertTrue(any(p["v"] == 10000.0 and p["edge"] == "high" for p in outliers))
        self.assertFalse(any(p["v"] == 50.0 for p in outliers))

    def test_outlier_run_collapses_to_one_extreme(self):
        from cycle import rise_chart

        values = [float(i) for i in range(1, 101)] + [10000.0, 10001.0, 10002.0]
        _, _, outliers = rise_chart._bounds(values, 1)
        highs = [p for p in outliers if p["edge"] == "high"]
        self.assertEqual(len(highs), 1)
        self.assertEqual(highs[0]["v"], 10002.0)

    def test_data_exposes_outliers_and_marks_extreme(self):
        from cycle import rise_chart

        data = payload_of()
        data["series"][-1]["pe"] = 10000.0
        lanes = {lane["key"]: lane for lane in rise_chart._data(data)["lanes"]}
        self.assertTrue(any(p["v"] == 10000.0 for p in lanes["pe"]["outliers"]))
        self.assertLess(lanes["pe"]["max"], 10000.0)
        html = render.render_rise(data, "顺灏股份", "002565")
        self.assertIn("菱形 = 超出稳健显示范围的极值", html)


class TestThin(unittest.TestCase):
    def test_spike_and_report_change_survive_stride(self):
        rows = []
        for i in range(600):
            rows.append({
                "d": f"20{18 + i // 52}-{1 + (i % 52) // 4:02d}-{(i % 4) * 7 + 1:02d}",
                "idx": 3000.0, "px": 10.0, "rev": 1e9, "ded": 1e8, "cf": 1e8,
                "pe": 20.0, "pb": 2.0, "ps": 2.0,
            })
        spike = rows[301]["d"]
        rows[301]["px"] = 100.0           # 一周尖峰，按等步长会被跳过
        report = rows[299]["d"]
        rows[299]["rev"] = 2e9            # 财报换期
        charted = rise._thin(rows, [])
        kept = {r["d"] for r in charted}
        self.assertIn(spike, kept)
        self.assertIn(report, kept)
        self.assertEqual(charted[0]["d"], rows[0]["d"])
        self.assertEqual(charted[-1]["d"], rows[-1]["d"])


if __name__ == "__main__":
    unittest.main()
