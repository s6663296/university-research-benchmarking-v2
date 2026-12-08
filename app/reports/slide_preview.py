"""把產生好的簡報畫成網頁預覽：讀 python-pptx 的投影片，依原位置排出文字框、色塊、表格與折線圖。

只支援簡報產生器用到的元素（pptx_report.DeckBuilder）。所有尺寸換成 cqw（投影片寬度的百分比），
預覽框寬度改變時版面與字級一起縮放；字的換行由瀏覽器決定，可能和 PowerPoint 略有差異。
"""

import base64
import math
from dataclasses import dataclass, field

from pptx.chart.plot import BarPlot
from pptx.enum.dml import MSO_FILL
from pptx.enum.shapes import MSO_SHAPE, MSO_SHAPE_TYPE
from pptx.enum.text import MSO_ANCHOR, PP_ALIGN
from pptx.oxml.ns import qn
from pptx.presentation import Presentation as Deck
from pptx.text.text import _Run

PT = 12700                      # EMU per point
DEFAULT_PT = 18                 # 沒有指定字級時（PowerPoint 預設）
LEVEL_INDENT = 457200           # 第二層段落的預設縮排
ANCHOR = {MSO_ANCHOR.MIDDLE: "center", MSO_ANCHOR.BOTTOM: "flex-end"}
ALIGN = {PP_ALIGN.CENTER: "center", PP_ALIGN.RIGHT: "right", PP_ALIGN.JUSTIFY: "justify"}


@dataclass
class Slide:
    background: str
    items: list[dict] = field(default_factory=list)


def _hex(color) -> str | None:
    return f"#{color}" if color is not None else None


def _fill(fill) -> str | None:
    return _hex(fill.fore_color.rgb) if fill.type == MSO_FILL.SOLID else None


def _para_pt(para) -> float:
    """段落的字級：取最大的文字片段；空段落依段落結尾的字級（PowerPoint 以此決定空行高度）。"""
    sizes = [r.font.size.pt if r.font.size else DEFAULT_PT for r in para.runs]
    if sizes:
        return max(sizes)
    end = para._p.find(qn("a:endParaRPr"))
    return int(end.get("sz")) / 100 if end is not None and end.get("sz") else DEFAULT_PT


class _Units:
    def __init__(self, slide_width: int):
        self.width = slide_width

    def cq(self, emu) -> str:
        return f"{emu / self.width * 100:.3f}cqw"

    def box(self, shape) -> str:
        return (f"left:{self.cq(shape.left)};top:{self.cq(shape.top)};"
                f"width:{self.cq(shape.width)};height:{self.cq(shape.height)}")

    def font(self, pt: float) -> str:
        return self.cq(pt * PT)

    def runs(self, para) -> list[dict | None]:
        """段落內的文字片段；None 代表段落內換行（\\v）。"""
        out = []
        for child in para._p:
            if child.tag == qn("a:br"):
                out.append(None)
            elif child.tag == qn("a:r"):
                f = _Run(child, para).font
                color = _hex(f.color.rgb) if f.color.type is not None else None
                style = f"font-size:{self.font(f.size.pt if f.size else DEFAULT_PT)}"
                if color:
                    style += f";color:{color}"
                if f.bold:
                    style += ";font-weight:700"
                mark = child.find(f"{qn('a:rPr')}/{qn('a:highlight')}/{qn('a:srgbClr')}")
                if mark is not None:
                    style += f";background:#{mark.get('val')}"
                out.append(dict(text=child.text or "", style=style))
        return out

    def paragraphs(self, frame) -> list[dict]:
        paras = []
        for para in frame.paragraphs:
            ppr = para._p.pPr
            mar = ppr.get("marL") if ppr is not None else None
            left = int(mar) if mar is not None else para.level * LEVEL_INDENT
            indent = int(ppr.get("indent", 0)) if ppr is not None else 0
            # 段落本身也要設字級：否則行高沿用網頁字級，預覽縮小時每行都被撐高、表格超出版面
            style = [f"font-size:{self.font(_para_pt(para))}", f"text-align:{ALIGN.get(para.alignment, 'left')}"]
            if left:
                style.append(f"padding-left:{self.cq(left)}")
            if indent:
                style.append(f"text-indent:{self.cq(indent)}")
            if para.space_before:
                style.append(f"margin-top:{self.cq(para.space_before)}")
            paras.append(dict(style=";".join(style), runs=self.runs(para)))
        return paras

    def frame_style(self, frame) -> str:
        return (f"padding:{self.cq(frame.margin_top)} {self.cq(frame.margin_right)} "
                f"{self.cq(frame.margin_bottom)} {self.cq(frame.margin_left)};"
                f"justify-content:{ANCHOR.get(frame.vertical_anchor, 'flex-start')}")


def _outline(u: _Units, shape) -> str:
    """有框線的圖形（直條圖頁本系所的紅色圓角框）：框線顏色、粗細與圓角。"""
    line = getattr(shape, "line", None)
    if line is None or line.fill.type != MSO_FILL.SOLID:
        return ""
    style = f";border:{u.cq(line.width or PT)} solid {_hex(line.color.rgb)}"
    try:
        rounded = shape.auto_shape_type == MSO_SHAPE.ROUNDED_RECTANGLE
    except (AttributeError, ValueError):
        rounded = False
    if rounded:
        radius = shape.adjustments[0] if len(shape.adjustments) else 0.16667     # PowerPoint 預設圓角
        style += f";border-radius:{u.cq(min(shape.width, shape.height) * radius)}"
    return style


def _text(u: _Units, shape) -> dict | None:
    fill = _fill(shape.fill) if hasattr(shape, "fill") else None
    has_text = shape.has_text_frame and shape.text_frame.text.strip()
    outline = _outline(u, shape)
    if not has_text and not fill and not outline:
        return None
    style = u.box(shape) + outline
    if fill:
        style += f";background:{fill}"
    if not has_text:
        return dict(kind="box", style=style)
    frame = shape.text_frame
    return dict(kind="text", style=f"{style};{u.frame_style(frame)}", paras=u.paragraphs(frame))


def _table(u: _Units, shape) -> dict:
    table = shape.table
    rows = []
    for r, row in enumerate(table.rows):
        cells = []
        for c, cell in enumerate(row.cells):
            if cell.is_spanned:
                continue
            style = [f"padding:{u.cq(cell.margin_top)} {u.cq(cell.margin_right)} "
                     f"{u.cq(cell.margin_bottom)} {u.cq(cell.margin_left)}",
                     f"vertical-align:{ {MSO_ANCHOR.MIDDLE: 'middle', MSO_ANCHOR.BOTTOM: 'bottom'}.get(cell.vertical_anchor, 'top')}"]
            fill = _fill(cell.fill)
            if fill:
                style.append(f"background:{fill}")
            cells.append(dict(rowspan=cell.span_height if cell.is_merge_origin else 1,
                              colspan=cell.span_width if cell.is_merge_origin else 1,
                              style=";".join(style), paras=u.paragraphs(cell.text_frame)))
        rows.append(dict(height=u.cq(row.height), cells=cells))
    return dict(kind="table", style=f"left:{u.cq(shape.left)};top:{u.cq(shape.top)};width:{u.cq(shape.width)}",
                cols=[u.cq(col.width) for col in table.columns], rows=rows)


def _nice_top(hi: float, digits: int) -> tuple[float, float]:
    """數值軸的最大值與間距：最大值留約 5% 空間（同 PowerPoint），至多約八格、間距取 1/2/5 × 10^n，
    且不小於刻度標籤能顯示的最小單位（整數格式就不會出現 0.5 的格線）。"""
    hi = max(hi * 1.05, 10 ** -digits)
    raw = max(hi / 8, 10 ** -digits)
    mag = 10 ** math.floor(math.log10(raw))
    step = next(m * mag for m in (1, 2, 5, 10) if m * mag >= raw - 1e-12)
    return math.ceil(hi / step - 1e-9) * step, step


def _decimals(number_format: str) -> int:
    return len(number_format.split(".")[1]) if "." in number_format else 0


def _em(text: str) -> float:
    return sum(0.6 if ord(ch) < 0x2E80 else 1.0 for ch in text)


def _manual_plot(chart) -> tuple[float, float, float, float] | None:
    """繪圖區的手動版面（x、y、寬、高佔圖框的比例）；沒有設定時為 None。"""
    plot_area = chart._chartSpace.find(qn("c:chart")).find(qn("c:plotArea"))
    manual = plot_area.find(f"{qn('c:layout')}/{qn('c:manualLayout')}")
    if manual is None:
        return None
    try:
        return tuple(float(manual.find(qn(f"c:{k}")).get("val")) for k in "xywh")
    except (AttributeError, TypeError, ValueError):
        return None


def _shows_values(series) -> bool:
    flag = series._element.find(f"{qn('c:dLbls')}/{qn('c:showVal')}")
    return flag is not None and flag.get("val") in ("1", "true")


def _label_decimals(series, default: int) -> int:
    """數值標籤的小數位數（標籤自己的格式；刻度只顯示到 0.2 這種位數，不能拿來用）。"""
    fmt = series._element.find(f"{qn('c:dLbls')}/{qn('c:numFmt')}")
    return _decimals(fmt.get("formatCode")) if fmt is not None else default


def _fill_hex(series) -> str | None:
    fill = series.format.fill
    return _hex(fill.fore_color.rgb) if fill.type == MSO_FILL.SOLID else None


def _chart_border(u: _Units, chart) -> str:
    """圖表區的外框（c:chartSpace/c:spPr/a:ln）：有設定時加在 SVG 外圍。"""
    ln = chart._chartSpace.find(f"{qn('c:spPr')}/{qn('a:ln')}")
    color = ln.find(f"{qn('a:solidFill')}/{qn('a:srgbClr')}") if ln is not None else None
    if color is None:
        return ""
    return f";border:{u.cq(int(ln.get('w', 9525)))} solid #{color.get('val')};box-sizing:border-box;background:#fff"


def _chart(u: _Units, shape) -> dict:
    """折線圖或直條圖（可加折線）畫成 SVG（座標單位為 pt）：灰色格線、底部類別與圖例；
    直條依數列顏色，折線依原本的顏色與粗細，有數值標籤的折線把數值標在點的上方。"""
    chart = shape.chart
    w, h = shape.width / PT, shape.height / PT
    size = chart.font.size.pt if chart.font.size else 11
    plots = list(chart.plots)
    cats = [str(c) for c in plots[0].categories]
    bar_series = [s for p in plots if isinstance(p, BarPlot) for s in p.series]
    line_series = [s for p in plots if not isinstance(p, BarPlot) for s in p.series]
    gap = next((p.gap_width for p in plots if isinstance(p, BarPlot)), 150) / 100
    digits = _decimals(chart.value_axis.tick_labels.number_format)
    values = [v for p in plots for s in p.series for v in s.values if v is not None]
    axis = chart.value_axis
    if axis.maximum_scale and axis.major_unit:
        top, step = axis.maximum_scale, axis.major_unit
    else:
        top, step = _nice_top(max(values, default=0), digits)
    ticks = [i * step for i in range(round(top / step) + 1)]

    # 圖例：由左到右排、每行置中，放不下就換行（直條為色塊、折線為線段）
    rows: list[list[dict]] = [[]]
    for s, kind in [*((s, "bar") for s in bar_series), *((s, "line") for s in line_series)]:
        color = (_fill_hex(s) if kind == "bar" else _hex(s.format.line.color.rgb)) or "#7f7f7f"
        item = dict(name=s.name, color=color, kind=kind, w=22 + _em(s.name) * size + 14)
        if rows[-1] and sum(d["w"] for d in rows[-1]) + item["w"] > w - 16:
            rows.append([])
        rows[-1].append(item)
    labels = [f"{t:.{digits}f}" for t in ticks]
    line_h = size * 1.5
    legend_top = h - 6 - (len(rows) * line_h if rows[0] else 0)
    manual = _manual_plot(chart)
    if manual:                         # 跟 PowerPoint 一樣把繪圖區放在指定位置（紅框依此對齊）
        mx, my, mw, mh = manual
        left, right, plot_top, bottom = mx * w, (mx + mw) * w, my * h, (my + mh) * h
        cat_y = bottom + size * 1.1
    else:
        cat_y = legend_top - size * 1.3
        bottom, plot_top = cat_y - size * 1.1, size * 0.9
        left = max(_em(t) for t in labels) * size + 10
        right = w - 10
    legend = []
    for i, row in enumerate(rows):
        x = (w - sum(d["w"] for d in row) + 14) / 2
        for d in row:
            legend.append(dict(d, x=round(x, 1), y=round(legend_top + (i + 0.5) * line_h, 1)))
            x += d["w"]

    def ypos(v):
        return bottom - (bottom - plot_top) * min(v, top) / top

    band = (right - left) / max(len(cats), 1)
    xs = [left + (i + 0.5) * band for i in range(len(cats))]
    bars = []
    if bar_series:
        bw = band / (len(bar_series) + gap)
        for j, s in enumerate(bar_series):
            color = _fill_hex(s) or "#7f7f7f"
            for x, v in zip(xs, s.values):
                if v is None:
                    continue
                y = ypos(v)
                bars.append(dict(x=round(x - len(bar_series) * bw / 2 + j * bw, 1), y=round(y, 1),
                                 w=round(bw, 2), h=round(bottom - y, 1), color=color))
    lines = []
    for s in line_series:
        points = [(x, ypos(v)) if v is not None else None for x, v in zip(xs, s.values)]
        paths, current = [], []
        for p in [*points, None]:
            if p is None:
                if len(current) > 1:
                    paths.append(" ".join(f"{x:.1f},{y:.1f}" for x, y in current))
                current = []
            else:
                current.append(p)
        width = s.format.line.width.pt if s.format.line.width else 2
        marker = s.marker.size if hasattr(s, "marker") and s.marker.size else 6
        places = _label_decimals(s, digits)
        texts = ([dict(x=round(p[0], 1), y=round(p[1] - marker / 2 - 4, 1), text=f"{v:.{places}f}")
                  for p, v in zip(points, s.values) if p is not None] if _shows_values(s) else [])
        lines.append(dict(color=_hex(s.format.line.color.rgb) or "#7f7f7f", width=width, paths=paths,
                          marks=[(round(x, 1), round(y, 1)) for x, y in filter(None, points)], r=marker / 2,
                          labels=texts))
    return dict(kind="chart", style=u.box(shape) + _chart_border(u, chart), w=f"{w:.1f}", h=f"{h:.1f}", size=size,
                grid=[dict(y=round(ypos(t), 1), label=label) for t, label in zip(ticks, labels)],
                left=round(left, 1), right=round(right, 1), bottom=round(bottom, 1),
                cats=[dict(x=round(x, 1), label=c) for x, c in zip(xs, cats)], cat_y=round(cat_y, 1),
                bars=bars, lines=lines, legend=legend)


def deck_preview(prs: Deck, only: int | None = None) -> list[Slide]:
    """全部投影片的預覽；給 only 時只轉換那一張（編輯版面時一次只看一頁）。"""
    u = _Units(prs.slide_width)
    slides = []
    for i, slide in enumerate(prs.slides):
        if only is not None and i != only:
            continue
        background = "#ffffff"
        if not slide.follow_master_background:
            background = _fill(slide.background.fill) or background
        page = Slide(background)
        for shape in slide.shapes:
            if shape.shape_type == MSO_SHAPE_TYPE.PICTURE:      # AI 圖表分析的圖片頁
                src = f"data:{shape.image.content_type};base64,{base64.b64encode(shape.image.blob).decode()}"
                page.items.append(dict(kind="image", style=u.box(shape), src=src))
            elif shape.has_chart:
                page.items.append(_chart(u, shape))
            elif shape.has_table:
                page.items.append(_table(u, shape))
            elif item := _text(u, shape):
                page.items.append(item)
        slides.append(page)
    return slides
