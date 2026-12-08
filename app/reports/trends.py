"""逐年趨勢（docs/design/2026-11-23-趨勢圖評估.md 第一階段：系所層級）。

只用已存的逐篇資料（出版年與各篇指標）按年份分組計算，不呼叫 API，舊分析也能補畫。
網頁、pptx、xlsx 共用這裡的數字。

- 篇數類（論文總篇數、Q1、Top 1%、Top 10%、國際合著）畫逐年篇數，不除以教師數：
  系統只有單一學年度的教師數，逐年師均要每一年的教師數，還沒決定怎麼對應
- FWCI 畫逐年平均（該年有值論文的平均）
"""

import math
from collections.abc import Iterable
from dataclasses import dataclass
from decimal import Decimal

from sqlalchemy.orm import Session

from app.db.models import Run
from app.elsevier.scival import PubMetrics
from app.metrics.compute import round2
from app.metrics.indicators import BY_ID, Indicator
from app.reports.provenance import Explainer
from app.reports.tables import indicator_table

TREND_INDICATORS = ("total", "q1", "top1", "top10", "intl_collab", "fwci")
# 被引相關指標：新論文還來不及被引用，最近一兩年一定偏低
CITATION_BASED = frozenset({"top1", "top10", "fwci"})
RECENT_NOTE = "最近一兩年的論文發表時間短、被引次數還在累積，Top 1%、Top 10%、FWCI 通常偏低，不一定代表表現下滑。"


# 直條圖縱軸：平均類指標（FWCI）某校某年論文少時，一篇高被引論文就能把該年平均拉到近 20，縱軸被撐大、
# 其他柱子全擠在底部。這種「孤立的尖峰」（比下一高的柱子大 SPIKE_RATIO 倍以上）不列入縱軸範圍，
# 柱子截在頂端、另標實際數值。篇數類不截：篇數多就是規模大，照實畫。
SPIKE_RATIO = 2
MAX_SPIKES = 3           # 最多截幾根；尖峰比這多就不是個別異常，照實畫
CLIP_MIN_GAIN = 2.5      # 照實畫時其他柱子只剩不到 1/2.5（40%）的高度才截；差不多就照實畫，不為一點空間截掉本系所的好成績
CLIP_HEADROOM = 1.15     # 有截斷時，Overall 最高點上方留空間給它的數值標籤，不和截斷柱的數值疊在一起


def bar_axis_basis(bars: list[float], lines: list[float]) -> float:
    """直條圖縱軸要涵蓋的最大值。折線（Overall）的點一律涵蓋；回傳值小於最大柱時，超出的柱子要截斷標示。"""
    highest = max([*bars, *lines], default=0)
    ranked = sorted(bars, reverse=True)
    spikes = 0
    while spikes < len(ranked) - 1 and ranked[spikes + 1] > 0 and ranked[spikes] > ranked[spikes + 1] * SPIKE_RATIO:
        spikes += 1
    if spikes == 0 or spikes > MAX_SPIKES:
        return highest
    basis = max(ranked[spikes], *lines, max(lines, default=0) * CLIP_HEADROOM)
    return basis if highest > basis * CLIP_MIN_GAIN else highest


# 直條圖每組柱子的寬度上限：單位少（例如院內只有本系所一個）時照實平分整張圖寬，柱子會胖成色塊。
# 不滿這麼多組時，繪圖區照這麼多組的寬度算、置中，柱子跟一般七、八組時一樣粗。
BAR_MIN_SLOTS = 7


def bar_span(groups: int) -> tuple[float, float]:
    """繪圖區實際使用的（左側留白, 寬度），以整個可用寬度為 1 的比例；組數夠多時是 (0, 1)。"""
    width = min(1.0, max(groups, 1) / BAR_MIN_SLOTS)
    return (1 - width) / 2, width


def nice_axis(hi: float, decimals: int) -> tuple[float, float]:
    """數值軸最大值與間距：約十格以內、間距取 1/2/5 × 10^n，且不小於刻度能顯示的最小單位。"""
    touching = hi > 0                                    # 有資料：最高的柱子剛好落在刻度上時要多留一格
    hi = max(hi, 10 ** -decimals)
    raw = max(hi / 10, 10 ** -decimals)
    mag = 10 ** math.floor(math.log10(raw))
    step = next(m * mag for m in (1, 2, 5, 10) if m * mag >= raw - 1e-12)
    if decimals == 0:
        step = max(round(step), 1)
    top = math.ceil(hi / step - 1e-9) * step
    if touching and top - hi < 1e-9:                    # 柱子剛好頂到上緣（例如篇數全是 1）：多留一格
        top += step
    return round(top, decimals + 3), step


def bar_axis(bars: list[float], lines: list[float], decimals: int, clip: bool) -> tuple[float, float]:
    """直條圖縱軸的（最大值, 間距）：簡報與網頁共用，兩邊的刻度一致。clip：平均類指標才截斷尖峰。"""
    return nice_axis(bar_axis_basis(bars, lines) if clip else max([*bars, *lines], default=0), decimals)


def trend_label(ind: Indicator) -> str:
    return f"{ind.label}（逐年平均）" if ind.aggregate == "mean" else f"{ind.label}（逐年篇數）"


def yearly_values(pubs: Iterable[PubMetrics], years: list[int], ind: Indicator) -> dict[int, Decimal | None]:
    """篇數類：該年符合條件的篇數；平均類：該年有值論文的平均（該年沒有值為 None）。出版年不在期間內的不計。"""
    by_year: dict[int, list[PubMetrics]] = {y: [] for y in years}
    for p in pubs:
        if p.year in by_year:
            by_year[p.year].append(p)
    out: dict[int, Decimal | None] = {}
    for y, ps in by_year.items():
        if ind.aggregate == "count":
            out[y] = Decimal(len(ps) if ind.field is None else sum(1 for p in ps if getattr(p, ind.field)))
        else:
            vals = [getattr(p, ind.field) for p in ps if getattr(p, ind.field) is not None]
            out[y] = round2(sum(vals, Decimal(0)) / len(vals)) if vals else None
    return out


@dataclass
class Series:
    unit_id: int
    label: str          # 對標比較只列校名，院內比較只列系所名（同一張圖上不重複）
    is_ncu: bool        # 要標紅加粗的「本系所」：對標比較是中大那一列；院內比較每列都是中大，只標 own_unit_id
    values: dict[int, Decimal | None]   # 沒抓完、查無論文的單位整條為 None


@dataclass
class TrendChart:
    indicator_id: str
    comparison: str
    key: str
    years: list[int]
    series: list[Series]

    @property
    def indicator(self) -> Indicator:
        return BY_ID[self.indicator_id]

    @property
    def has_data(self) -> bool:
        return any(v is not None for s in self.series for v in s.values.values())


def _short_label(label: str, comparison: str) -> str:
    dept, _, school = label.rpartition("-")
    return school if comparison == "benchmark" and dept else label


def trend_chart(session: Session, run_id: int, comparison: str, key: str, indicator_id: str,
                explainer: Explainer | None = None, own_unit_id: int | None = None) -> TrendChart:
    """單位順序與指標表相同（依整個期間的值由高到低），本系所與指標表一樣不另外移到最前面。

    own_unit_id：要標示的本系所；不給時對標比較標中大那一列，院內比較（全是中大）都不標。"""
    explainer = explainer or Explainer(session, run_id)
    run = session.get(Run, run_id)
    years = list(range(run.period_from, run.period_to + 1))
    ind = BY_ID[indicator_id]
    table = indicator_table(session, run_id, comparison, key, indicator_id, explainer=None)
    series = []
    for row in table.rows:
        pubs = explainer.pubs(row.unit_id)
        values = yearly_values(pubs, years, ind) if pubs else dict.fromkeys(years)
        own = row.unit_id == own_unit_id if own_unit_id is not None else row.is_ncu and comparison != "college"
        series.append(Series(row.unit_id, _short_label(row.label, comparison), own, values))
    return TrendChart(indicator_id, comparison, key, years, series)


def fmt_trend(value: Decimal | None, ind: Indicator) -> str:
    if value is None:
        return "—"
    return f"{value:.2f}" if ind.aggregate == "mean" else str(int(value))

