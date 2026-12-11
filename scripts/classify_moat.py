# -*- coding: utf-8 -*-
"""按经营范围/行业规则，把 moat_type 粗分一遍（模糊判定，不读公告）。

**一次性脚本，不参与主流程。** 不进 `run.py`、不进测试；坏了不修，重跑一遍即可。
它是 `ARCHITECTURE.md` §6 里那条「允许的例外」：取的是公告正文 / PDF（不是行情数据），
直连巨潮 / 东财并直写 `shared.db.annotation`，跑完即弃。**别照它的写法写新代码**——
主流程里取数一律走 `stock_data_fetch`，写 `shared.db` 一律走数据层。

口径（用户 2026-11-16 明确："简单处理，不需要那么严格，大概、模糊都可以"）
--------------------------------------------------------------------
这是**粗判**，不是核实。判定依据只有两样：`stock.business`（经营范围原文）
和 `stock.industry`（东财一级行业）。规则按"越具体越优先"排序，取加权分最高的
一类（命中位置越靠前越可能是主业）。

2026-12-06 修订：加四道闸，治「关键词子串碰撞」
--------------------------------------------
第一版把裸「出版」「港口」「电网」「景区」当子串匹配、命中一次就给正结论，结果
「出版物零售」「期刊出版」「不含出版发行」「港口机械」「机场弱电工程」全被判成
垄断性（5031 条里 442 条是这么来的，已人工纠错）。现在每个词都要过四关：

1. **行业闸**：`FAMILY` 里登记的词只在对应行业里算数（「码头」只认交通运输，
   粤电力 A 的"电厂码头"、招商蛇口的"邮轮码头"就不再算）。
2. **语境闸**：命中词后面紧跟"设备/工程/设计/施工/零售…"一律不算（`EQUIP_AFTER`）。
3. **概念闸**：命中词前面是"智能/智慧/数字/绿色/生态"，是概念不是权利（`SMART_BEFORE`）。
4. **否定闸**：命中词前面有"不含/除外/禁止/不得/不涉及"，反义表述（`NEG_BEFORE`）。

另外把「供电/电网」收窄到「供电营业区/地方电网/输配电业务」：发电集团经营范围里
几乎都有"供(配)电业务"，那是许可范围，不是区域排他（华电国际、能辉科技就栽在这）。

已知局限（写在 note 里，别假装没有）
  · **技术壁垒判不出来**：份额数据不在经营范围里。所以未被规则命中的公司
    一律记「无标注」，其中一定漏掉真龙头（宁德时代这类靠规则是抓不到的）。
  · 「独家品种」只有表述里带"独家/保密/中药保护"才抓得到，实际独家品种
    更多藏在药品批件里。
  · 规则没有出现过的类型（网络）不自动判。
  · 经营范围更新滞后于公司实际业务：某只票的经营范围只剩"投资活动"时，
    规则判不出它真正的主业（东莞控股、重庆路桥这类要人工补依据）。

用法
----
    python3 scripts/classify_moat.py --dry-run        # 只看分布
    python3 scripts/classify_moat.py                  # 写入（只改「待核实」的行）
    python3 scripts/classify_moat.py --overwrite      # 连旧的结论一起重判

重判有风险：`--overwrite` 会把东财 F10 判读、人工核实的结论一起覆盖掉。真要做，
先看清 `--dry-run` 的分布，再决定要不要分批。
"""
from __future__ import annotations

import argparse
import re
import sqlite3
import sys
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from stock_data_fetch import annotation as A  # noqa: E402

DB = ROOT / "data" / "shared.db"
DAY = "2026-12-06"
NOTE = "规则粗判（经营范围关键词，{day} 修订版），未读公告——模糊判定，仅供粗筛"

_UTIL = frozenset({"公用事业", "环保"})
_TRANS = frozenset({"交通运输"})
_TRAVEL = frozenset({"休闲、生活及专业服务", "社会服务", "文化传媒", "传媒"})

#: 命中词后面紧跟这些 → 说的是"设计/施工/卖设备"，不是"拥有这项经营权"。
#: 「港口机械」「机场弱电工程」「供水设备」「矿山设计院」都属于这一类。
EQUIP_AFTER = re.compile(
    r"^(设备|器材|系统|工程|建设|施工|安装|改造|制造|设计|研发|咨询|批发|零售|"
    r"出租|代理|贸易|租赁|装备|机械|规划|勘察|勘测|监理|总承包|技术服务|技术开发|"
    r"估算|评估|报告编制|及控制设备|专用设备|配件|销售(?!经营))")

#: 命中词前面紧跟这些 → "智能矿山/智慧港口/数字出版"是概念词，不是权利。
SMART_BEFORE = re.compile(r"(智能|智慧|数字|绿色|生态|虚拟|模拟)$")

#: 命中词前面有这些 → 反义表述，不算数（「不含出版物出版」「危险化学品除外」）。
NEG_BEFORE = re.compile(r"(不含|除外|禁止|不得|不涉及|不从事)[^，,；;。]{0,6}$")

#: 供热/热力在发电集团里是"配套业务"（华电国际、国电电力都有），不是区域特许。
#: 判据：经营范围的**主业区**（前 80 字）先出现发电/售电，就不认供热。
POWER = re.compile(r"发电|电力生产|电力、热力|电厂|供电业务|售电")
HEAT = frozenset({"供暖", "供热", "热力生产", "热力供应", "集中供热", "热网"})
#: 供水/污水/垃圾类业务与发电同时出现时（垃圾焚烧发电、生物质电厂），仍算特许经营，
#: 因为电站是配套、特许项目才是主体。
WATER_WASTE = re.compile(r"供水|自来水|给水|污水|垃圾|燃气|天然气")
HEAT_RE = re.compile(r"供暖|供热|热力生产|热力供应|集中供热|热网")
#: "生物质燃气/沼气/秸秆气"是发电燃料，不是城市管道燃气特许经营。
#: 湖南发展、百川畅银就是靠「燃气」两个字被判成特许经营的。
BIOGAS = re.compile(r"生物质|沼气|秸秆|填埋气|发生炉")
#: 收费公路类词后面跟"运输/货运/客运"，说的是物流业务（中储股份「公路、水路、铁路运输」），
#: 不是收费权。
ROAD = frozenset({"高速公路", "高等级公路", "等级公路", "公路管理与养护", "公路", "桥梁", "隧道", "路桥"})

#: 每条是 (类型, 正则, 允许行业集合或 None, 一句依据)。
#: 行业集合为 None = 这个词本身足够具体，不看行业（"图书出版""特许经营"）。
#: 踩过的坑：
#:   · 把"保险""烟草""危险化学品经营"放进来 → 机场因"保险兼业代理"被判成牌照、
#:     国贸因"零售烟草"被判成牌照、包钢因"危化品经营"被判成牌照。全是附带业务。
#:   · 特许经营要排在配额牌照前面：机场/港口的经营范围里几乎都有"保险兼业代理"。
#:   · 裸「出版」「港口」「机场」「景区」「供电」不能单独认（2026-12-06 修订）。
RULES: list[tuple[str, re.Pattern, frozenset[str] | None, str]] = [
    ("特许经营", re.compile(
        r"特许经营|专营权|收费权|收费公路|路桥收费|公路收费"), None,
     "区域排他经营/特许权"),
    ("特许经营", re.compile(
        r"高速公路|高等级公路|等级公路|公路管理与养护|公路|桥梁|隧道|路桥"), _TRANS,
     "公路/桥梁收费权"),
    ("特许经营", re.compile(
        r"(大桥|桥梁|隧道)[^，,；;。]{0,4}(经营|收费|通行费)|通行费"), _TRANS,
     "桥梁/隧道收费权"),
    ("特许经营", re.compile(
        r"铁路运输|铁路客货运输|铁路旅客运输|铁路货物运输|铁路线路|"
        r"城市轨道交通|地铁运营|地铁经营|轨道交通运营"), _TRANS,
     "线路/场站特许经营"),
    ("特许经营", re.compile(r"机场|港口|码头|港务|候机楼(经营|管理|租赁|商业)|候船"), _TRANS,
     "机场/港口区域排他经营"),
    ("特许经营", re.compile(r"燃气|天然气"), _UTIL,
     "城市燃气区域特许经营"),
    ("特许经营", re.compile(r"供水|自来水|给水|制水"), _UTIL,
     "供水区域特许经营"),
    ("特许经营", re.compile(r"供暖|供热|热力生产|热力供应|集中供热|热网"), _UTIL,
     "供热管网区域特许"),
    #: 只认「供电营业区/地方电网/输配电业务」这种"区域"表述。裸「供电」「电网经营」
    #: 是发电集团的经营范围套话（国电电力、华电国际都有），不构成区域排他。
    ("特许经营", re.compile(r"供电营业区|地方电网|输配电业务"), _UTIL,
     "供电营业区/电网特许"),
    ("特许经营", re.compile(r"景区|索道"), _TRAVEL,
     "景区/索道区域特许经营"),
    ("特许经营", re.compile(
        r"图书出版|出版物出版|教材出版|出版发行|出版社|报刊出版"), None,
     "出版资质/区域发行"),
    ("特许经营", re.compile(
        r"IPTV|有线电视(传输|网络|运营|节目)|广播电视传输|广播电视节目传送|广播电视网络|广播电视台"),
     None, "广电传输牌照"),
    ("特许经营", re.compile(r"殡葬"), None, "殡葬区域特许经营"),
    #: 「配额」这两个字**不能单独出现**：经营范围里它是进出口套话，而且多是否定式。
    #: 2026-11-16 第一版把裸「配额」放进来，99 只被误判成配额牌照，原文分别是
    #: "涉及配额、许可证管理"（大名城）、"从事**非**配额许可证管理…出口业务"
    #: （生益科技）、"不涉及国营贸易、进出口配额许可证"（江西铜业）——全是反义。
    #: 所以只保留"稀土配额/出口配额"这种真的配额制表述。
    #: 「免税」加行业闸：中国国航的"机上免税品"、机场的免税店招标都不是持有牌照的那一方。
    ("配额牌照", re.compile(r"免税"), frozenset({"商贸零售"}), "免税牌照"),
    ("配额牌照", re.compile(
        r"血液制品|单采血浆|食盐定点|食盐生产|卷烟生产|"
        r"定点生产|民用爆炸物品|军品|武器装备|核材料|核电运营|核电站运营|核电厂运营|"
        r"稀土配额|出口配额"),
     None, "行政许可/配额类准入"),
    ("独家品种", re.compile(
        r"独家品种|独家生产|国家保密|保密配方|中药保护"), None, "独家品种/保密配方"),
    ("独家资源", re.compile(
        r"采矿权|探矿权|采矿|矿区|资源储量|地质勘查|盐湖|稀土(矿|资源|精矿|开采)|"
        r"磷矿|锂矿|钾盐|油气田|林权|"
        r"煤炭开采|矿山开采|矿产开采|矿产资源开采|非煤矿山"), None,
     "矿产资源/自然垄断"),
]

#: 行业兜底：经营范围写得含糊（"一般项目：…凭营业执照依法自主开展经营活动"）时，
#: 用行业给一个宽口径的判断——但必须**业务里真有基础设施**才算。
#: 2026-12-06 之前是"交通运输一律特许经营"，于是建发股份、物产中大、浙商中拓
#: 这些贸易公司全被算成了特许经营；现在第三种元素是必须命中的业务正则。
INDUSTRY_FALLBACK: dict[str, tuple[str, str, re.Pattern]] = {
    "公用事业": ("特许经营", "公用事业里的供水/燃气/供热/污水/垃圾处理多为区域特许",
                 re.compile(r"供水|自来水|燃气|天然气|供热|热力|污水|垃圾")),
    "交通运输": ("特许经营", "交通基础设施（公路/铁路/机场/港口）多为特许经营或收费权",
                 re.compile(r"公路|高速|路桥|桥梁|隧道|铁路|轨道|地铁|机场|港口|码头|收费")),
    "传媒": ("特许经营", "出版/广电/IPTV 属牌照经营",
             re.compile(r"出版|广播电视|IPTV|有线电视")),
    "文化传媒": ("特许经营", "出版/广电/IPTV 属牌照经营",
                 re.compile(r"出版|广播电视|IPTV|有线电视")),
    "银行": ("配额牌照", "金融牌照", re.compile(r".")),
    "非银金融": ("配额牌照", "金融牌照", re.compile(r".")),
    "国防军工": ("配额牌照", "军品科研生产许可", re.compile(r".")),
}


def _in_exclusion(biz: str, pos: int, word: str) -> bool:
    """命中词是否落在"（除…）""（…除外）"这种排除性括号里。

    经营范围里的排除项常写成长句：「化工原料(除危险化学品、监控化学品、烟花爆竹、
    民用爆炸物品、易制毒化学品)的销售」。否定词离命中词十几个字，`NEG_BEFORE` 的
    12 字窗口够不着，于是食品添加剂公司被判成民爆特许。所以改看**括号段**。
    """
    left = max(biz.rfind("(", 0, pos), biz.rfind("（", 0, pos))
    if left >= 0:
        closed = max(biz.rfind(")", left, pos), biz.rfind("）", left, pos))
        if closed < left:                       # 命中词还在这个括号里
            if re.search(r"不含|除外|不涉及|不从事|除|非", biz[left:pos]):
                return True
    tail = biz[pos + len(word):pos + len(word) + 8]
    return bool(re.match(r"[^，,；;。]{0,4}除外", tail))


def _hit(word: str, biz: str, pos: int) -> bool:
    """四道闸：行业闸在表里做，这里管语境、概念、否定、排除括号，外加"供热是不是副业"。"""
    if NEG_BEFORE.search(biz[max(0, pos - 12):pos]):
        return False
    if SMART_BEFORE.search(biz[max(0, pos - 6):pos]):
        return False
    if EQUIP_AFTER.search(biz[pos + len(word):pos + len(word) + 8]):
        return False
    if _in_exclusion(biz, pos, word):
        return False
    if word in ("燃气", "天然气") and (BIOGAS.search(biz[max(0, pos - 14):pos])
                                        or BIOGAS.search(biz[pos + len(word):pos + len(word) + 14])):
        return False                                 # 生物质燃气/沼气，不是城市燃气
    if word in ROAD and re.search(r"运输|货运|客运", biz[pos + len(word):pos + len(word) + 10]):
        return False                                 # 公路运输，不是收费权
    if word in HEAT:
        if pos >= 100:
            return False                             # 热力出现在附段（亨通股份「热力生产和供应」）
        m = POWER.search(biz[:80])
        if m and m.start() < pos:
            return False                             # 发电集团先出现发电，供热是配套
    return True


def classify(business: str, industry: str) -> tuple[str, str]:
    """按命中位置加权取最高分的那一类。

    为什么要加权：经营范围里"主业"和"附带业务"混在一起。第一版按规则顺序取第一个
    命中，结果包钢因末尾的"污水处理"被判成特许经营、中国国贸因"零售烟草"被判成
    牌照。经营范围通常把主业写在最前面，所以命中的位置越靠前、越可能是真主业。
    """
    biz = business or ""
    ind = industry or ""
    best: tuple[int, int, str, str, str] | None = None   # (score, -order, 类型, 命中词, 依据)
    for order, (mtype, pat, inds, why) in enumerate(RULES):
        if inds is not None and ind not in inds:
            continue                                     # 行业闸：词与行业对不上，不算
        score, first_word = 0, ""
        for m in pat.finditer(biz):
            word = m.group(0)
            if not _hit(word, biz, m.start()):
                continue
            pos = m.start()
            score += 4 if pos < 80 else (2 if pos < 200 else 1)
            if not first_word:
                first_word = word
        if score <= 0:
            continue
        cand = (score, -order, mtype, first_word, why)
        if best is None or cand[:2] > best[:2]:
            best = cand
    if best:
        _, _, mtype, word, why = best
        return mtype, f"经营范围命中「{word}」：{why}"
    #: 发电/售电为主业：经营范围里的"供(配)电业务"是许可范围，不是区域排他。
    #: 华电国际、国电电力、能辉科技都是栽在这句话上。
    #: 但垃圾焚烧/污水类公司经营范围也把"发电"写在前面，所以要看有没有水务固废业务。
    if POWER.search(biz[:80]) and not WATER_WASTE.search(biz):
        return "无标注", "发电/售电为主业：经营许可不等于区域特许"
    fb = INDUSTRY_FALLBACK.get(ind)
    if fb:
        for m in fb[2].finditer(biz):
            word, pos = m.group(0), m.start()
            if pos >= 100:
                continue                              # 兜底只看主业区，后段是附带业务
            if not _hit(word, biz, pos):
                continue
            #: 兜底的业务词后面跟着"装备/设备/制造/销售" → 是卖设备的，不是运营商
            #: （能辉科技「生活垃圾处理装备制造」就是这么混进来的）。
            if re.search(r"装备|设备|制造|销售|研发|设计|工程", biz[pos + len(word):pos + len(word) + 12]):
                continue
            return fb[0], f"行业「{ind}」兜底：{fb[1]}"
    return "无标注", "经营范围未见牌照/特许/独家/资源类表述"


def main() -> int:
    ap = argparse.ArgumentParser(description="按规则粗分 moat_type（模糊判定）")
    ap.add_argument("--db", default=str(DB))
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--overwrite", action="store_true",
                    help="连旧结论一起重判（默认只动「待核实」）")
    a = ap.parse_args()

    conn = sqlite3.connect(a.db)
    conn.row_factory = sqlite3.Row

    rows = conn.execute(
        "select s.symbol, s.name, s.industry, s.business, a.moat_type "
        "from stock s left join annotation a on a.symbol=s.symbol and a.kind='moat'").fetchall()

    todo, skipped = [], 0
    for r in rows:
        cur = r["moat_type"]
        if cur and cur != "待核实" and not a.overwrite:
            skipped += 1
            continue
        mtype, why = classify(r["business"] or "", r["industry"] or "")
        todo.append((r["symbol"], r["name"], cur, mtype, why))

    dist = Counter(t[3] for t in todo)
    print(f"待处理 {len(todo)} 只｜跳过已有结论 {skipped} 只"
          + ("（dry-run）" if a.dry_run else ""))
    for k, v in dist.most_common():
        print(f"  {k:6s} {v}")
    print("\n样例：")
    for sym, name, cur, mtype, why in todo[:6]:
        print(f"  {sym} {name[:6]:6s} {cur or '—':5s} → {mtype:5s} {why}")

    if a.dry_run:
        conn.close()
        return 0

    for sym, name, cur, mtype, why in todo:
        A.put(conn, sym, moat_type=mtype, evidence=why,
              verified=None, note=NOTE.format(day=DAY))
    conn.commit()

    print("\n写入后 annotation 现状：")
    for k, v in conn.execute(
            "select moat_type, count(*) from annotation where kind='moat' "
            "group by 1 order by 2 desc"):
        print(f"  {k:6s} {v}")
    conn.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
