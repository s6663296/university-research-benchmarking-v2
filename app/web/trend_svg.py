"""結果頁「逐年趨勢」分頁的線圖與直條圖：伺服器端產生 SVG（系統在校內離線使用，不載入外部圖表套件）。"""

import math
from decimal import Decimal
from html import escape

from markupsafe import Markup

from app.reports.trends import TrendChart, bar_axis, bar_span, fmt_trend

W, H = 560, 280
PAD_L, PAD_R, PAD_T, PAD_B = 48, 28, 14, 30
NCU_COLOR = "#c00000"
OTHER_COLORS = ("#2e75b6", "#70ad47", "#7f7f7f", "#7030a0", "#00b0f0", "#bf9000", "#1f3864", "#a5a5a5", "#548235",
                "#c55a11")


def _axis(v: float, whole: bool) -> tuple[float, float]:
    """y 軸上限與刻度間距：間距取 1、2、2.5、5 × 10^n，最多五格；篇數類間距為整數。"""
    if v <= 0:
        return 1.0, 0.25 if not whole else 1.0
    mag = 10 ** math.floor(math.log10(v / 4))
    for m in ((1, 2, 5, 10) if whole else (1, 2, 2.5, 5, 10)):
        step = m * mag
        if whole and step < 1:
            continue
        if step * 5 >= v:
            break
    return math.ceil(v / step - 1e-9) * step, step


# 結果頁用系統配色：本系所沿用表格強調的主色，其他單位用低彩度、彼此可分的色（簡報圖仍用上面兩組）
WEB_NCU_COLOR = "#1f5c99"
WEB_OTHER_COLORS = ("#d08a3c", "#5a9e8f", "#a0607e", "#8a96a3", "#b5a33a", "#c46a5a", "#7a6fb0", "#4f8a5b",
                    "#9a6b4f", "#b0b0b0")


def series_colors(chart: TrendChart, own: str = NCU_COLOR, palette: tuple[str, ...] = OTHER_COLORS) -> list[str]:
    others = iter(palette * 3)
    return [own if s.is_ncu else next(others) for s in chart.series]


def web_colors(chart: TrendChart) -> list[str]:
    return series_colors(chart, WEB_NCU_COLOR, WEB_OTHER_COLORS)


def trend_svg(chart: TrendChart) -> Markup:
    """一個單位一條折線；本系所主色加粗；沒有值的年份斷開。滑鼠移到點上顯示數值。"""
    ind = chart.indicator
    values = [float(v) for s in chart.series for v in s.values.values() if v is not None]
    top, step = _axis(max(values, default=0), ind.aggregate != "mean")
    years = chart.years
    plot_w, plot_h = W - PAD_L - PAD_R, H - PAD_T - PAD_B

    def x(i: int) -> float:
        return PAD_L + (plot_w * i / (len(years) - 1) if len(years) > 1 else plot_w / 2)

    def y(v: float) -> float:
        return PAD_T + plot_h * (1 - v / top)

    parts = [f'<svg class="trend-chart" viewBox="0 0 {W} {H}" role="img" '
             f'aria-label="{escape(ind.label)}逐年趨勢">']
    for k in range(round(top / step) + 1):
        v = k * step
        label = f"{round(v, 6):g}"
        parts.append(f'<line x1="{PAD_L}" x2="{W - PAD_R}" y1="{y(v):.1f}" y2="{y(v):.1f}" class="grid"/>'
                     f'<text x="{PAD_L - 6}" y="{y(v) + 4:.1f}" text-anchor="end">{label}</text>')
    for i, yr in enumerate(years):
        parts.append(f'<text x="{x(i):.1f}" y="{H - 8}" text-anchor="middle">{yr}</text>')
    # 本系所最後畫，蓋在其他線上面
    order = sorted(zip(chart.series, web_colors(chart)), key=lambda p: p[0].is_ncu)
    for s, color in order:
        width = 3 if s.is_ncu else 1.5
        segments, current = [], []
        for i, yr in enumerate(years):
            v = s.values[yr]
            if v is None:
                if current:
                    segments.append(current)
                current = []
            else:
                current.append((i, v))
        if current:
            segments.append(current)
        for seg in segments:
            if len(seg) > 1:
                pts = " ".join(f"{x(i):.1f},{y(float(v)):.1f}" for i, v in seg)
                parts.append(f'<polyline points="{pts}" fill="none" stroke="{color}" stroke-width="{width}"/>')
            for i, v in seg:
                tip = f"{s.label} {years[i]}：{fmt_trend(Decimal(v), ind)}"
                parts.append(f'<circle cx="{x(i):.1f}" cy="{y(float(v)):.1f}" r="{4 if s.is_ncu else 3}" '
                             f'fill="{color}"><title>{escape(tip)}</title></circle>')
    parts.append("</svg>")
    return Markup("".join(parts))


# 直條圖（研發處過往簡報樣式，與系所簡報的直條圖相同）：橫軸各單位、每年一根柱，
# 平均類指標加整期 Overall 折線與數值，本系所紅色圓角框
YEAR_COLORS = ("#ed7d31", "#a5a5a5", "#ffc000", "#5b9bd5", "#70ad47", "#264478", "#9e480e", "#636363", "#997300",
               "#255e91")
OVERALL_COLOR = "#4472c4"
BW, BH = 1100, 380
MIN_BW = 500                                         # 單位少、圖縮窄時的最小寬度，圖例排得下
B_PAD_L, B_PAD_R, B_PAD_T, B_PAD_B = 52, 16, 30, 72


def bar_svg(chart: TrendChart, overall: dict[int, Decimal | None] | None = None) -> Markup:
    """overall：單位 → 整個期間的值（只有平均類指標給，畫成 Overall 折線）。整條沒有資料的單位不畫。"""
    ind = chart.indicator
    years = chart.years
    series = [s for s in chart.series if any(v is not None for v in s.values.values())]
    overall = overall or {}
    bars = [float(v) for s in series for v in s.values.values() if v is not None]
    lines = [float(v) for s in series if (v := overall.get(s.unit_id)) is not None]
    mean = ind.aggregate == "mean"
    top, step = bar_axis(bars, lines, 2 if mean else 0, mean)   # 同簡報；極端值截在頂端另標數值
    plot_w, plot_h = BW - B_PAD_L - B_PAD_R, BH - B_PAD_T - B_PAD_B
    bottom = B_PAD_T + plot_h
    n = max(len(series), 1)
    _, share = bar_span(n)                           # 同簡報：單位少時整張圖縮窄，柱子不會胖成色塊
    width = max(round(B_PAD_L + plot_w * share + B_PAD_R), MIN_BW)
    plot_l = (width - plot_w * share - B_PAD_L - B_PAD_R) / 2 + B_PAD_L
    plot_r = plot_l + plot_w * share
    band = plot_w * share / n
    gap = 2.19                                       # 柱組間距（柱寬倍數），同過往簡報
    bar = band / (len(years) + gap)

    def y(v: float) -> float:
        return B_PAD_T + plot_h * (1 - min(v, top) / top)

    def cx(i: int) -> float:
        return plot_l + band * (i + 0.5)

    parts = [f'<svg class="trend-chart bar" viewBox="0 0 {width} {BH}" style="max-width:{width}px" role="img" '
             f'aria-label="{escape(ind.label)}逐年直條圖">']
    for k in range(round(top / step) + 1):
        v = k * step
        parts.append(f'<line x1="{plot_l:.1f}" x2="{plot_r:.1f}" y1="{y(v):.1f}" y2="{y(v):.1f}" class="grid"/>'
                     f'<text x="{plot_l - 6:.1f}" y="{y(v) + 4:.1f}" text-anchor="end">{round(v, 6):g}</text>')
    for i, s in enumerate(series):
        left = cx(i) - len(years) * bar / 2
        for k, yr in enumerate(years):
            v = s.values[yr]
            if v is None:
                continue
            tip = f"{s.label} {yr}：{fmt_trend(Decimal(v), ind)}"
            parts.append(f'<rect x="{left + k * bar:.1f}" y="{y(float(v)):.1f}" width="{bar:.1f}" '
                         f'height="{bottom - y(float(v)):.1f}" fill="{YEAR_COLORS[k % len(YEAR_COLORS)]}">'
                         f'<title>{escape(tip)}</title></rect>')
            if float(v) > top:                      # 截斷的柱子：頂端上方標實際數值
                parts.append(f'<text x="{left + (k + 0.5) * bar:.1f}" y="{B_PAD_T - 6}" text-anchor="middle" '
                             f'class="clip-label" fill="{YEAR_COLORS[k % len(YEAR_COLORS)]}">'
                             f'{fmt_trend(Decimal(v), ind)}</text>')
        weight = ' style="font-weight:700;fill:#c00000"' if s.is_ncu else ""
        per_line = max(int(band * 0.92 / 13), 2)           # 放不下就折行（最多兩行，第二行太長用 …）
        rows = [s.label[:per_line], s.label[per_line:]] if len(s.label) > per_line else [s.label]
        if len(rows) > 1 and len(rows[1]) > per_line:
            rows[1] = rows[1][:per_line - 1] + "…"
        spans = "".join(f'<tspan x="{cx(i):.1f}" dy="{0 if k == 0 else 15}">{escape(r)}</tspan>'
                        for k, r in enumerate(rows))
        parts.append(f'<text x="{cx(i):.1f}" y="{bottom + 18}" text-anchor="middle"{weight}>'
                     f'<title>{escape(s.label)}</title>{spans}</text>')
    points = [(cx(i), y(float(v)), v) for i, s in enumerate(series) if (v := overall.get(s.unit_id)) is not None]
    if points:
        pts = " ".join(f"{px:.1f},{py:.1f}" for px, py, _ in points)
        parts.append(f'<polyline points="{pts}" fill="none" stroke="{OVERALL_COLOR}" stroke-width="2.5"/>')
        for px, py, v in points:
            parts.append(f'<circle cx="{px:.1f}" cy="{py:.1f}" r="4" fill="{OVERALL_COLOR}"/>'
                         f'<text x="{px:.1f}" y="{py - 9:.1f}" text-anchor="middle" class="overall-label">'
                         f'{fmt_trend(Decimal(v), ind)}</text>')
    own = next((i for i, s in enumerate(series) if s.is_ncu), None)
    if own is not None and len(series) > 1:            # 圖上只有本系所時不用圈
        group = [min(float(v), top) for v in series[own].values.values() if v is not None]
        if (v := overall.get(series[own].unit_id)) is not None:
            group.append(float(v))
        clipped = any(v >= top for v in group)
        peak = y(max(group, default=0)) - (28 if points or clipped else 10)
        top_y = max(peak, 2)
        parts.append(f'<rect x="{cx(own) - band * 0.46:.1f}" y="{top_y:.1f}" width="{band * 0.92:.1f}" '
                     f'height="{bottom + 28 - top_y:.1f}" rx="6" fill="none" stroke="#ff0000" stroke-width="2.5"/>')
    # 圖例：每年一個色塊，平均類指標加 Overall
    items = [(str(yr), YEAR_COLORS[k % len(YEAR_COLORS)], "bar") for k, yr in enumerate(years)]
    if points:
        items.append(("Overall", OVERALL_COLOR, "line"))
    lx = width / 2 - len(items) * 70 / 2
    ly = BH - 14
    for label, color, kind in items:
        if kind == "bar":
            parts.append(f'<rect x="{lx:.1f}" y="{ly - 9}" width="11" height="11" fill="{color}"/>')
        else:
            parts.append(f'<line x1="{lx - 4:.1f}" x2="{lx + 15:.1f}" y1="{ly - 3.5}" y2="{ly - 3.5}" '
                         f'stroke="{color}" stroke-width="2.5"/><circle cx="{lx + 5.5:.1f}" cy="{ly - 3.5}" r="3.5" '
                         f'fill="{color}"/>')
        parts.append(f'<text x="{lx + 18:.1f}" y="{ly}">{label}</text>')
        lx += 70
    parts.append("</svg>")
    return Markup("".join(parts))
