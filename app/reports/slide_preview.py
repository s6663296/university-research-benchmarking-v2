"""把產生好的簡報畫成網頁預覽：讀 python-pptx 的投影片，依原位置排出文字框、色塊、表格與折線圖。

只支援簡報產生器用到的元素（pptx_report.DeckBuilder）。所有尺寸換成 cqw（投影片寬度的百分比），
預覽框寬度改變時版面與字級一起縮放；字的換行由瀏覽器決定，可能和 PowerPoint 略有差異。
"""

import math
from dataclasses import dataclass, field

from pptx.enum.dml import MSO_FILL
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


def _text(u: _Units, shape) -> dict | None:
    fill = _fill(shape.fill) if hasattr(shape, "fill") else None
    has_text = shape.has_text_frame and shape.text_frame.text.strip()
    if not has_text and not fill:
        return None
    style = u.box(shape)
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


def _chart(u: _Units, shape) -> dict:
    """折線圖畫成 SVG（座標單位為 pt）：灰色格線、底部年份與圖例，每條線依原本的顏色與粗細。"""
    chart = shape.chart
    w, h = shape.width / PT, shape.height / PT
    size = chart.font.size.pt if chart.font.size else 11
    plot = chart.plots[0]
    cats = [str(c) for c in plot.categories]
    series = list(plot.series)
    digits = _decimals(chart.value_axis.tick_labels.number_format)
    values = [v for s in series for v in s.values if v is not None]
    top, step = _nice_top(max(values, default=0), digits)
    ticks = [i * step for i in range(round(top / step) + 1)]

    # 圖例：由左到右排、每行置中，放不下就換行
    rows: list[list[dict]] = [[]]
    for s in series:
        item = dict(name=s.name, color=_hex(s.format.line.color.rgb) or "#7f7f7f", w=22 + _em(s.name) * size + 14)
        if rows[-1] and sum(d["w"] for d in rows[-1]) + item["w"] > w - 16:
            rows.append([])
        rows[-1].append(item)
    # 由下往上：圖例、年份、繪圖區
    line_h = size * 1.5
    legend_top = h - 6 - (len(rows) * line_h if series else 0)
    cat_y = legend_top - size * 1.3
    bottom, plot_top = cat_y - size * 1.1, size * 0.9
    labels = [f"{t:.{digits}f}" for t in ticks]
    left = max(_em(t) for t in labels) * size + 10
    right = w - 10
    legend = []
    for i, row in enumerate(rows):
        x = (w - sum(d["w"] for d in row) + 14) / 2
        for d in row:
            legend.append(dict(d, x=round(x, 1), y=round(legend_top + (i + 0.5) * line_h, 1)))
            x += d["w"]

    def ypos(v):
        return bottom - (bottom - plot_top) * v / top

    band = (right - left) / max(len(cats), 1)
    xs = [left + (i + 0.5) * band for i in range(len(cats))]
    lines = []
    for s in series:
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
        lines.append(dict(color=_hex(s.format.line.color.rgb) or "#7f7f7f", width=width, paths=paths,
                          marks=[(round(x, 1), round(y, 1)) for x, y in filter(None, points)], r=(s.marker.size or 6) / 2))
    return dict(kind="chart", style=u.box(shape), w=f"{w:.1f}", h=f"{h:.1f}", size=size,
                grid=[dict(y=round(ypos(t), 1), label=label) for t, label in zip(ticks, labels)],
                left=round(left, 1), right=round(right, 1), bottom=round(bottom, 1),
                cats=[dict(x=round(x, 1), label=c) for x, c in zip(xs, cats)], cat_y=round(cat_y, 1),
                lines=lines, legend=legend)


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
            if shape.has_chart:
                page.items.append(_chart(u, shape))
            elif shape.has_table:
                page.items.append(_table(u, shape))
            elif item := _text(u, shape):
                page.items.append(item)
        slides.append(page)
    return slides
