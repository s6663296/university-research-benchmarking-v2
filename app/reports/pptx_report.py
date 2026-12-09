"""每個系所一份簡報，依範例報告的結構產出（設計 §9.2）。表格與文字為主，本系所列標紅；
設定開啟時另加「逐年趨勢」章（PowerPoint 原生圖表：線圖時本系所紅色加粗；
直條圖時依研發處過往簡報的樣式，本系所紅框圈起）。

所有頁面套用同一套版面（16:9）：
  頂部　章節標籤（例如「III. 資訊管理學系各指標比較」）＋ 頁面標題 ＋ 細線 ＋ 灰色副標（指標重要性）
  中段　表格（深藍表頭、淺灰間隔列、本系所紅字），由上往下拉高填滿版面
  底部　左：計算方式（公式），右：資料來源註腳
  頁尾　報告名稱與頁碼
各區塊由上而下排列、互不重疊（測試會檢查）。
"""

import io
import json
import math
import re
from dataclasses import dataclass
from datetime import date
from functools import cached_property
from decimal import Decimal
from itertools import groupby
from pathlib import Path
from typing import TYPE_CHECKING

from lxml import etree
from pptx import Presentation
from pptx.presentation import Presentation as Deck
from pptx.chart.data import CategoryChartData
from pptx.enum.chart import XL_CHART_TYPE, XL_LEGEND_POSITION, XL_MARKER_STYLE
from pptx.dml.color import RGBColor
from pptx.enum.shapes import MSO_SHAPE
from pptx.enum.text import MSO_ANCHOR, PP_ALIGN
from pptx.oxml.ns import qn
from pptx.util import Emu, Pt

from sqlalchemy.orm import Session

from app.ai import chart_images
from app.db.models import Run
from app.db.settings_store import get_setting
from app.funding.service import count_text, funding_table, funding_warnings, money
from app.mapping.parser import NCU_SHEET, is_ncu
from app.mapping.service import units_of
from app.metrics.indicators import BY_ID, RANKING_TEXT, importance_note
from app.reports.deck_layout import (AI_NOTE_H, BOTTOM, COL_BODY_GAP, COL_BODY_H, COL_BODY_Y, COL_HEAD_H, COL_HEAD_Y, CONTENT_W,
                                     FOOTER_H, FOOTER_RULE_Y, FOOTER_Y, GAP, HALF_W, KICKER_H, KICKER_Y, LABEL_H,
                                     LABEL_Y, LEFT_X, MARGIN, NOTE_H, NOTE_Y, RIGHT_X, RULE_H, RULE_Y, SLIDE_H,
                                     SLIDE_W, SUB_H, SUB_Y, SUMMARY_Y, TABLE_Y, TITLE_H, TITLE_Y, MIN_SIZE, RULE_GAP,
                                     ROLES, Box, Layout, PageRef)
from app.reports.emphasis import emphasis, plain, strip_bullet
from app.reports.report_text import INDICATOR_KEYS, ReportText, report_values
from app.reports.provenance import Explainer
from app.reports.tables import IndicatorTable, Row, fmt, indicator_table, summary_table
from app.reports.trends import (CITATION_BASED, RECENT_NOTE, TREND_INDICATORS, TrendChart, bar_axis, bar_span,
                                trend_chart, trend_label)

if TYPE_CHECKING:
    from app.ai.service import SummaryDraft

TEMPLATE = Path(__file__).resolve().parents[2] / "templates" / "report_template.pptx"

# 配色與字型
FONT = "Microsoft JhengHei"      # 微軟正黑體（中英文同一字型）
NAVY = RGBColor(0x1F, 0x38, 0x64)
BLUE = RGBColor(0x2E, 0x75, 0xB6)
GRAY = RGBColor(0x59, 0x59, 0x59)
LIGHT = RGBColor(0xF2, 0xF2, 0xF2)
WHITE = RGBColor(0xFF, 0xFF, 0xFF)
RED = RGBColor(0xFF, 0x00, 0x00)

# 表格自動排版：由大到小試字級，直到欄寬放得下、總高度不超出版面
FONT_SIZES = (20, 18, 16, 14, 12, 11, 10, 9)
DEFAULT_MAX_SIZE = 16            # 一般表格最大 16pt；欄位少的表格（計畫經費）可指定到 20pt
ROW_MAX = 520000                 # 表格拉高填滿版面時，每列高度上限（列數少時不會過高）
FUNDING_ROW_MAX = 640000
FUNDING_COLS = (0.21, 0.10, 0.14, 0.14, 0.14, 0.13, 0.14)  # 計畫經費表欄寬比例（系所名稱最長、件數最短）
PAD_X, PAD_Y = 64000, 22860
LINE = 1.3                       # 行高 / 字級（中文字型行距較大，取保守值）
WIDTH_SAFETY = 1.1               # 字寬估計的安全係數：實際字型略寬於估計，避免剛好放得下卻被換行
PT = 12700                       # EMU per point
TEXT_INSETS = 2 * 45720          # 文字框預設的上下留白
TEXT_MAX_PT, TEXT_MIN_PT = 18, 12             # 文字頁字級範圍
SUMMARY_MAX_PT, SUMMARY_MIN_PT = 24, 16       # AI 總結要點：簡報給主管看，字要大
HEAD_GAP, SECTION_GAP = 40000, 160000        # 文字頁：小標與內文、區塊之間的間距
# 兩欄頁（研發處簡報的「現況／挑戰」版面）：左欄黃、右欄藍，□ 條列，重點紅字，底部 AI 註記
YELLOW = RGBColor(0xF5, 0xB8, 0x00)
AI_NOTE = "※本頁由 AI 依系統數據統整"
COL_MAX_PT, COL_MIN_PT = 20, 14
TOC_MIN = 0.6                    # 目錄框太小時字級最多縮到 60%
LEVEL_INDENT = 457200            # 目錄子項（第二層段落）的預設縮排
MIN_READABLE_PT = 8              # 預覽中低於此字級的框標示「字太小」
PARA_GAP = 0.45                  # 兩點之間的空白（字級倍數）

def _font(run, size=None, bold=None, color=None):
    """統一字型：中英文都用微軟正黑體。顏色要在字型之前設定（XML 元素順序）。"""
    f = run.font
    if size is not None:
        f.size = size
    if bold is not None:
        f.bold = bold
    if color is not None:
        f.color.rgb = color
    f.name = FONT
    rpr = run._r.get_or_add_rPr()
    if rpr.find(qn("a:ea")) is None:
        ea = etree.SubElement(rpr, qn("a:ea"))
        ea.set("typeface", FONT)
        rpr.find(qn("a:latin")).addnext(ea)


def _text(slide, text: str, left, top, width, height, size=Pt(14), color=GRAY, bold=False, align=None,
          anchor=MSO_ANCHOR.TOP):
    box = slide.shapes.add_textbox(Emu(left), Emu(top), Emu(width), Emu(height))
    frame = box.text_frame
    frame.word_wrap = True
    frame.vertical_anchor = anchor
    frame.margin_left = frame.margin_right = 0
    for i, line in enumerate(text.split("\n")):
        para = frame.paragraphs[0] if i == 0 else frame.add_paragraph()
        if align is not None:
            para.alignment = align
        run = para.add_run()
        run.text = line
        _font(run, size, bold, color)
    return box


def _text_fits(text: str, width: int, height: int, size: float) -> bool:
    unit = size * PT                     # 文字框可換行，不需要表格欄寬的安全係數
    lines = sum(max(1, math.ceil(_em(p) * unit / max(width, 1))) for p in text.split("\n"))
    return lines * size * PT * 1.2 + TEXT_INSETS <= height


def _fit_pt(text: str, width: int, height: int, max_pt: float, min_pt: float) -> tuple[float, bool]:
    """使用者改長文字或縮小框時由大到小試字級（每次 0.5pt）；回傳字級與是否放得下。"""
    size = max_pt
    while size > min_pt and not _text_fits(text, width, height, size):
        size -= 0.5
    size = max(size, min_pt)
    return size, _text_fits(text, width, height, size)


def _fit_size(text: str, width: int, height: int, max_pt: float, min_pt: float):
    return Pt(_fit_pt(text, width, height, max_pt, min_pt)[0])


def _half(pt: float) -> float:
    return round(pt * 2) / 2


def _rect(slide, left, top, width, height, color):
    shape = slide.shapes.add_shape(MSO_SHAPE.RECTANGLE, Emu(left), Emu(top), Emu(width), Emu(height))
    shape.fill.solid()
    shape.fill.fore_color.rgb = color
    shape.line.fill.background()
    shape.shadow.inherit = False
    return shape


def _em(text: str) -> float:
    """估計字寬（以字級為單位）：全形字 1，半形字 0.6。"""
    return sum(0.6 if ord(ch) < 0x2E80 else 1.0 for ch in text)


@dataclass
class _Fit:
    size: int
    widths: list[int]
    heights: list[int]
    ok: bool


def _spans(merges) -> dict[tuple[int, int], tuple[int, int]]:
    return {(r0, c0): (r1 - r0 + 1, c1 - c0 + 1) for (r0, c0), (r1, c1) in merges}


def _sizes(scale: float = 1.0, max_size: float = DEFAULT_MAX_SIZE) -> list[float]:
    """表格候選字級（由大到小）：FONT_SIZES 中不超過 max_size 者乘上表格倍率，取到 0.5pt。"""
    return list(dict.fromkeys(round(size * scale * 2) / 2 for size in FONT_SIZES if size <= max_size))


def _fit(rows: list[list[str]], header_rows: int, merges, width: int, max_height: int,
         sizes: list[float] | None = None) -> _Fit:
    """挑最大可用字級：資料格不斷行（單位欄依 \\n 斷行），表頭可斷行；欄寬按內容分配。"""
    spans = _spans(merges)
    covered = {(r, c) for (r0, c0), (rs, cs) in spans.items()
               for r in range(r0, r0 + rs) for c in range(c0, c0 + cs)} - set(spans)
    ncols = len(rows[0])
    # 多出來的寬度依表頭字數分配，表頭較長的欄位少斷行
    weight = [1 + sum(_em(rows[r][c]) for r in range(header_rows)
                      if (r, c) not in covered and spans.get((r, c), (1, 1))[1] == 1) for c in range(ncols)]
    sizes = sizes or _sizes()
    for size in sizes:
        def em(r):
            return size * PT * WIDTH_SAFETY * (1.05 if r < header_rows else 1.0)   # 表頭粗體略寬

        need = [0] * ncols
        for r, row in enumerate(rows):
            for c, text in enumerate(row):
                if (r, c) in covered or spans.get((r, c), (1, 1))[1] > 1:
                    continue
                if r < header_rows and "\n" not in text:
                    parts = re.findall(r"[!-~]+|\S", text)
                else:
                    parts = text.split("\n")
                w = max((_em(p) for p in parts), default=0) * em(r)
                need[c] = max(need[c], int(w) + 2 * PAD_X)
        spare = width - sum(need)
        if spare >= 0:
            widths = [n + int(spare * w / sum(weight)) for n, w in zip(need, weight)]
        else:
            widths = [n * width // sum(need) for n in need]
        widths[-1] += width - sum(widths)

        lines = [1] * len(rows)
        for r, row in enumerate(rows):
            for c, text in enumerate(row):
                if (r, c) in covered:
                    continue
                rs, cs = spans.get((r, c), (1, 1))
                inner = max(sum(widths[c:c + cs]) - 2 * PAD_X, 1)
                n = sum(max(1, math.ceil(_em(p) * em(r) / inner)) for p in text.split("\n"))
                for rr in range(r, r + rs):
                    lines[rr] = max(lines[rr], math.ceil(n / rs))
        heights = [int(n * size * PT * LINE) + 2 * PAD_Y for n in lines]
        ok = spare >= 0 and sum(heights) <= max_height
        if ok or size == sizes[-1]:
            return _Fit(size, widths, heights, ok)


def _fit_fixed(rows: list[list[str]], header_rows: int, widths: list[int], max_height: int,
               sizes: list[float]) -> _Fit:
    """欄寬固定時挑最大字級：每格（依手動換行分成多行）都放得下欄寬，且總高度不超出版面。"""
    for size in sizes:
        unit = size * PT * WIDTH_SAFETY
        fits = all(_em(line) * unit * (1.05 if r < header_rows else 1.0) + 2 * PAD_X <= widths[c]
                   for r, row in enumerate(rows) for c, text in enumerate(row) for line in text.split("\n"))
        heights = [int(max(len(t.split("\n")) for t in row) * size * PT * LINE) + 2 * PAD_Y for row in rows]
        if (fits and sum(heights) <= max_height) or size == sizes[-1]:
            return _Fit(size, list(widths), heights, fits)


def _table(slide, rows: list[list[str]], left, top, width, max_height, header_rows=1, merges=(),
           red_rows=(), red_cells=(), sizes: list[float] | None = None, row_max=ROW_MAX, ratios=None,
           name: str = "") -> _Fit:
    """表頭深藍白字、內容淺灰間隔列；字級自動挑最大可用，再把多餘高度分給內容列（每列有上限）。
    ratios 指定欄寬比例時以固定欄寬排版（否則依內容分配欄寬）。回傳實際採用的字級與是否放得下。"""
    sizes = sizes or _sizes()
    if ratios:
        widths = [int(width * r) for r in ratios]
        widths[-1] += width - sum(widths)
        fit = _fit_fixed(rows, header_rows, widths, max_height, sizes)
    else:
        fit = _fit(rows, header_rows, merges, width, max_height, sizes)
    shape = slide.shapes.add_table(len(rows), len(rows[0]), Emu(left), Emu(top), Emu(width), Emu(sum(fit.heights)))
    if name:
        shape.name = name
    table = shape.table
    table.first_row = True
    table.horz_banding = False
    for c, w in enumerate(fit.widths):
        table.columns[c].width = Emu(w)
    for r, h in enumerate(fit.heights):
        table.rows[r].height = Emu(h)
    for r, values in enumerate(rows):
        header = r < header_rows
        for c, value in enumerate(values):
            cell = table.cell(r, c)
            cell.text = value
            cell.margin_left = cell.margin_right = Emu(PAD_X)
            cell.margin_top = cell.margin_bottom = Emu(PAD_Y)
            cell.vertical_anchor = MSO_ANCHOR.MIDDLE
            cell.fill.solid()
            cell.fill.fore_color.rgb = NAVY if header else (LIGHT if (r - header_rows) % 2 else WHITE)
            for para in cell.text_frame.paragraphs:
                para.alignment = PP_ALIGN.LEFT if c == 0 and not header else PP_ALIGN.CENTER
                for run in para.runs:
                    red = r in red_rows or (r, c) in red_cells
                    _font(run, Pt(fit.size), header or (red and r in red_rows),
                          WHITE if header else (RED if red else RGBColor(0x26, 0x26, 0x26)))
    for (r0, c0), (r1, c1) in merges:
        table.cell(r0, c0).merge(table.cell(r1, c1))
    _stretch(table, header_rows, max_height, row_max)
    return fit


def _stretch(table, header_rows: int, max_height: int, row_max: int) -> None:
    """列數少時表格只佔上方一小塊：把多餘高度平均分給內容列，不超過 max_height，每列不超過 row_max。"""
    body = list(table.rows)[header_rows:]
    spare = max_height - sum(row.height for row in table.rows)
    if body and spare > 0:
        for row in body:
            row.height = Emu(min(row.height + spare // len(body), max(row.height, row_max)))


def _label(row: Row, comparison: str) -> str:
    """對標表的「系所-校名」拆兩行，單位欄才不會被擠得很寬或在字中間斷行。"""
    dept, _, school = row.label.rpartition("-")
    return f"{dept}\n{school}" if comparison == "benchmark" and dept else row.label


def _teachers(row: Row) -> str:
    if row.teachers is None:
        return "待確認"
    return f"{row.teachers}{'*' if row.teacher_manual else ''}"


def _count(value: Decimal | None) -> str:
    return "待確認" if value is None else str(int(value))


def _block_height(text: str, size: float, width: int = CONTENT_W) -> int:
    """文字頁區塊的文字框高度：行數估計同 _fit_size。"""
    lines = sum(max(1, math.ceil(_em(p) * size * PT / width)) for p in text.split("\n"))
    return int(lines * size * PT * LINE + TEXT_INSETS)


def _points(text: str | None) -> list[str]:
    """每行一點，去掉開頭的項目符號（簡報上統一用 □）。"""
    return [strip_bullet(line) for line in (text or "").splitlines() if line.strip()]


def _points_height(points: list[str], size: float, width: int) -> int:
    """一欄條列的總高度；□ 佔掉一個字寬。"""
    lines = sum(max(1, math.ceil((_em(plain(p)) + 1.5) * size * PT / width)) for p in points)
    return int(lines * size * PT * LINE + len(points) * size * PT * PARA_GAP + TEXT_INSETS)


def _chunk_points(points: list[str], size: float, width: int, avail: int) -> list[list[str]]:
    """放不下時以點為界分頁（單點本身過長就獨占一頁）。"""
    pages: list[list[str]] = [[]]
    for p in points:
        if pages[-1] and _points_height([*pages[-1], p], size, width) > avail:
            pages.append([])
        pages[-1].append(p)
    return pages


def _bullet_box(slide, points: list[str], left, top, width, height, size: float, box_color):
    """□ 條列文字框：□ 用欄位顏色，** 包住的片段標紅字。"""
    box = slide.shapes.add_textbox(Emu(left), Emu(top), Emu(width), Emu(height))
    frame = box.text_frame
    frame.word_wrap = True
    frame.margin_left = frame.margin_right = 0
    for i, point in enumerate(points):
        para = frame.paragraphs[0] if i == 0 else frame.add_paragraph()
        if i:
            para.space_before = Pt(size * PARA_GAP)
        hang = str(int(size * PT * 1.15))   # 凸排：換行後對齊 □ 之後的文字
        ppr = para._p.get_or_add_pPr()
        ppr.set("marL", hang)
        ppr.set("indent", "-" + hang)
        run = para.add_run()
        run.text = "□ "
        _font(run, Pt(size), True, box_color)
        for text, red in emphasis(point):
            run = para.add_run()
            run.text = text
            _font(run, Pt(size), red, RED if red else GRAY)
    return box


def _split_long(text: str, size: float, avail: int, width: int = CONTENT_W) -> list[str]:
    """單段高度超過一頁可用空間（扣掉小標）時，依字寬切成每塊都放得下的幾段。"""
    budget = avail - _block_height("標", size + 2, width) - HEAD_GAP - SECTION_GAP
    lines = max(int((budget - TEXT_INSETS) / (size * PT * LINE)) - 1, 1)   # 留一行給換行損耗
    limit = lines * width / (size * PT)
    chunks, current, used = [], "", 0.0
    for ch in text:
        width = _em(ch)
        if used + width > limit:
            chunks.append(current)
            current, used = "", 0.0
        current, used = current + ch, used + width
    return [*chunks, current] if current else chunks


def _paginate(sections: list[tuple[str, str]], size: float, avail: int,
              width: int = CONTENT_W) -> list[list[tuple[bool, str]]]:
    """依段落貪婪填頁，回傳每頁的區塊 (是否為小標, 文字)；相鄰段落併成一個文字框，小標不會落在頁尾。"""
    def height(blocks):
        return sum(_block_height(t, size + 2 if head else size, width) + (HEAD_GAP if head else SECTION_GAP)
                   for head, t in blocks)

    pages: list[list[tuple[bool, str]]] = [[]]
    for heading, body in sections:
        paras = [c for p in body.split("\n") if p.strip() for c in _split_long(p, size, avail, width)]
        for n, para in enumerate([None, *paras]):         # None 代表小標
            def add(page):
                if para is None:
                    return [*page, (True, heading)]
                if page and not page[-1][0]:
                    return [*page[:-1], (False, page[-1][1] + "\n" + para)]
                return [*page, (False, para)]

            # 小標與它的第一段一起試放，放不下就整組換頁
            if para is None:
                probe = [*pages[-1], (True, heading), (False, paras[0] if paras else "")]
            else:
                probe = add(pages[-1])
            if height(probe) > avail and pages[-1]:
                pages.append([])
            pages[-1] = add(pages[-1])
    return pages


TREND_CHAPTER = "逐年趨勢"
# 線圖配色：本系所紅色加粗，其他單位用不含紅色的色盤
OTHER_COLORS = ("2E75B6", "70AD47", "7F7F7F", "7030A0", "00B0F0", "BF9000", "1F3864", "A5A5A5", "548235", "C55A11")


def _ea_font(font) -> None:
    """圖表文字的中文字型：Font 物件只設定 latin，另外補 a:ea。"""
    font.name = FONT
    rpr = font._rPr
    if rpr.find(qn("a:ea")) is None:
        ea = etree.SubElement(rpr, qn("a:ea"))
        ea.set("typeface", FONT)
        latin = rpr.find(qn("a:latin"))
        if latin is not None:
            latin.addnext(ea)


def _line_chart(slide, chart: "TrendChart", box: Box, font_pt: float = 11, name: str = ""):
    """一個單位一條線；本系所紅色加粗。整條沒有資料的單位不畫（由頁底註明）。"""
    ind = chart.indicator
    series = [s for s in chart.series if any(v is not None for v in s.values.values())]
    data = CategoryChartData(number_format="0.00" if ind.aggregate == "mean" else "0")
    data.categories = [str(y) for y in chart.years]
    for s in series:
        data.add_series(s.label, [None if s.values[y] is None else float(s.values[y]) for y in chart.years])
    frame = slide.shapes.add_chart(XL_CHART_TYPE.LINE_MARKERS, Emu(box.x), Emu(box.y), Emu(box.w), Emu(box.h), data)
    if name:
        frame.name = name
    c = frame.chart
    c.font.size = Pt(font_pt)
    c.font.color.rgb = GRAY
    _ea_font(c.font)
    c.has_legend = True
    c.legend.position = XL_LEGEND_POSITION.BOTTOM
    c.legend.include_in_layout = False
    c.legend.font.size = Pt(font_pt)
    value_axis = c.value_axis
    value_axis.has_major_gridlines = True
    value_axis.major_gridlines.format.line.color.rgb = RGBColor(0xD9, 0xD9, 0xD9)
    value_axis.format.line.fill.background()
    value_axis.minimum_scale = 0
    value_axis.tick_labels.number_format = "0.00" if ind.aggregate == "mean" else "0"
    value_axis.tick_labels.number_format_is_linked = False
    others = iter(OTHER_COLORS * 3)
    for s, plot_series in zip(series, c.plots[0].series):
        color = RED if s.is_ncu else RGBColor.from_string(next(others))
        plot_series.smooth = False
        line = plot_series.format.line
        line.color.rgb = color
        line.width = Pt(3.5 if s.is_ncu else 1.75)
        marker = plot_series.marker
        marker.style = XL_MARKER_STYLE.CIRCLE
        marker.size = 8 if s.is_ncu else 6
        marker.format.fill.solid()
        marker.format.fill.fore_color.rgb = color
        marker.format.line.color.rgb = color
    return c


# 直條圖（研發處過往簡報「對標學校2021-2025 論文FWCI」的樣式）：橫軸各單位、每年一根柱，
# 平均類指標另加整期的 Overall 折線（有數值標籤），本系所用紅色圓角框圈起來
YEAR_COLORS = ("ED7D31", "A5A5A5", "FFC000", "5B9BD5", "70AD47", "264478", "9E480E", "636363", "997300", "255E91")
OVERALL_COLOR = "4472C4"
OVERALL_NAME = "Overall"
BAR_PLOT = (0.05, 0.03, 0.935, 0.76)     # 繪圖區（不含座標軸標籤）在圖框內的位置：x、y、寬、高的比例
BAR_PLOT_CLIPPED = (0.05, 0.09, 0.935, 0.70)   # 有柱子截斷時，繪圖區上方留一行標實際數值
MIN_CHART_SHARE = 0.45                   # 單位少、圖框縮窄時的最小寬度（佔原本圖框的比例），圖例排得下
FRAME_RADIUS = 0.06                      # 紅框圓角（佔短邊的比例）：小圓角，不要太可愛
FRAME_WIDTH_PT = 2
CHART_BORDER = "BFBFBF"                  # 整張圖外圍的細灰框：圖跟投影片背景分得開（同 Excel 圖表預設的外框）
CHART_BORDER_EMU = 9525                  # 0.75pt
BAR_GAP_WIDTH = 219                      # 柱組間距，同過往簡報
CHART_IMAGE_TOP = 120000                 # AI 圖表分析圖片頁：圖片上緣
CHART_IMAGE_BOTTOM = FOOTER_RULE_Y - 80000   # 圖片下緣（頁尾細線上方）


def _el(tag: str, **attrs):
    el = etree.Element(qn(tag))
    for k, v in attrs.items():
        el.set(k, str(v))
    return el


def _sub(parent, tag: str, **attrs):
    el = _el(tag, **attrs)
    parent.append(el)
    return el


def _solid(parent, color: str):
    fill = _sub(parent, "a:solidFill")
    _sub(fill, "a:srgbClr", val=color)
    return fill


def _overall_line(chart, number_format: str, font_pt: float) -> None:
    """把最後一個數列（Overall）從直條圖搬到同座標軸的折線圖：藍線、圓點、粗體數值標籤在點的上方。
    python-pptx 不支援組合圖，先當成直條數列寫進圖表（內嵌活頁簿才有這欄資料），再搬到 c:lineChart。"""
    plot_area = chart._chartSpace.find(qn("c:chart")).find(qn("c:plotArea"))
    bar = plot_area.find(qn("c:barChart"))
    ser = bar.findall(qn("c:ser"))[-1]
    bar.remove(ser)
    for tag in ("c:spPr", "c:invertIfNegative"):
        for el in ser.findall(qn(tag)):
            ser.remove(el)
    sp = _el("c:spPr")
    ln = _sub(sp, "a:ln", w=28575, cap="rnd")
    _solid(ln, OVERALL_COLOR)
    _sub(ln, "a:round")
    marker = _el("c:marker")
    _sub(marker, "c:symbol", val="circle")
    _sub(marker, "c:size", val=6)
    msp = _sub(marker, "c:spPr")
    _solid(msp, OVERALL_COLOR)
    _solid(_sub(msp, "a:ln", w=9525), OVERALL_COLOR)
    labels = _el("c:dLbls")
    _sub(labels, "c:numFmt", formatCode=number_format, sourceLinked=0)
    lsp = _sub(labels, "c:spPr")
    _sub(lsp, "a:noFill")
    _sub(_sub(lsp, "a:ln"), "a:noFill")
    tx = _sub(labels, "c:txPr")
    _sub(tx, "a:bodyPr")
    _sub(tx, "a:lstStyle")
    rpr = _sub(_sub(_sub(tx, "a:p"), "a:pPr"), "a:defRPr", sz=int(font_pt * 100), b=1)
    _solid(rpr, "404040")
    _sub(rpr, "a:latin", typeface=FONT)
    _sub(rpr, "a:ea", typeface=FONT)
    _sub(labels, "c:dLblPos", val="t")
    for tag, val in (("showLegendKey", 0), ("showVal", 1), ("showCatName", 0), ("showSerName", 0),
                     ("showPercent", 0), ("showBubbleSize", 0)):
        _sub(labels, f"c:{tag}", val=val)
    cat = ser.find(qn("c:cat"))
    for el in (sp, marker, labels):
        cat.addprevious(el)
    _sub(ser, "c:smooth", val=0)
    line = _el("c:lineChart")
    _sub(line, "c:grouping", val="standard")
    _sub(line, "c:varyColors", val=0)
    line.append(ser)
    _sub(line, "c:marker", val=1)
    for ax in bar.findall(qn("c:axId")):
        _sub(line, "c:axId", val=ax.get("val"))
    bar.addnext(line)


def _chart_border(chart) -> None:
    """圖表區（整個圖框）加直角細灰框、白底。沒寫 c:roundedCorners 時 PowerPoint 預設是圓角，要明寫 0。"""
    space = chart._chartSpace
    for tag in ("c:roundedCorners", "c:spPr"):
        for el in space.findall(qn(tag)):
            space.remove(el)
    rounded = _el("c:roundedCorners", val=0)
    date = space.find(qn("c:date1904"))
    if date is not None:
        date.addnext(rounded)
    else:
        space.insert(0, rounded)
    sp = _el("c:spPr")
    _solid(sp, "FFFFFF")
    _solid(_sub(sp, "a:ln", w=CHART_BORDER_EMU), CHART_BORDER)
    space.find(qn("c:chart")).addnext(sp)


def _manual_plot_area(chart, x: float, y: float, w: float, h: float) -> None:
    """繪圖區固定在圖框內的位置（不含座標軸標籤），紅框才算得出每組柱子的位置。"""
    plot_area = chart._chartSpace.find(qn("c:chart")).find(qn("c:plotArea"))
    old = plot_area.find(qn("c:layout"))
    if old is not None:
        plot_area.remove(old)
    layout = _el("c:layout")
    manual = _sub(layout, "c:manualLayout")
    _sub(manual, "c:layoutTarget", val="inner")
    _sub(manual, "c:xMode", val="edge")
    _sub(manual, "c:yMode", val="edge")
    for tag, val in (("x", x), ("y", y), ("w", w), ("h", h)):
        _sub(manual, f"c:{tag}", val=f"{val:.4f}")
    plot_area.insert(0, layout)


@dataclass
class BarGroup:
    label: str
    is_own: bool
    values: list[float | None]       # 依年份
    overall: float | None            # 整期的值（只有平均類指標畫 Overall 線）


def _bar_layout(box: Box, groups: int, clipped: bool) -> tuple[Box, tuple[float, float, float, float]]:
    """（圖框, 繪圖區比例）。單位少時繪圖區只用 bar_span 的寬度（柱子跟七、八組時一樣粗），
    圖框也跟著縮窄置中、邊框貼著內容，不留一大片空白；圖框至少 MIN_CHART_SHARE 寬，圖例才排得下。"""
    px, py, pw, ph = BAR_PLOT_CLIPPED if clipped else BAR_PLOT
    _, share = bar_span(groups)
    if share >= 1:
        return box, (px, py, pw, ph)
    left, right, plot = box.w * px, box.w * (1 - px - pw), box.w * pw * share
    width = max(left + plot + right, box.w * MIN_CHART_SHARE)
    pad = (width - left - plot - right) / 2
    frame = Box(int(box.x + (box.w - width) / 2), box.y, int(width), box.h)
    return frame, ((left + pad) / width, py, plot / width, ph)


MAX_LABEL_LINES = 3                      # 橫軸標籤最多折成幾行（系所全名較長時）


def _per_line(groups: list[BarGroup], box: Box, area, font_pt: float) -> int:
    """每組柱子下方一行放得下幾個字（中文字寬約等於字級）。"""
    band_pt = box.w * area[2] / max(len(groups), 1) / PT
    return max(int(band_pt * 0.9 / font_pt), 2)


def _label_lines(groups: list[BarGroup], box: Box, area, font_pt: float) -> int:
    """橫軸標籤水平排、放不下就折行（不旋轉、不截斷），估算最長的標籤要幾行。"""
    per_line = _per_line(groups, box, area, font_pt)
    longest = max((len(g.label) for g in groups), default=0)
    return min(max(math.ceil(longest / per_line), 1), MAX_LABEL_LINES)


def _wrap_label(label: str, per_line: int) -> str:
    """自己先換行（各行字數平均，不會剩一個字單獨一行）：PowerPoint 遇到放不下的標籤會隔一個才顯示一個，
    不會自動折行。"""
    if len(label) <= per_line:
        return label
    lines = min(math.ceil(len(label) / per_line), MAX_LABEL_LINES)
    size = math.ceil(len(label) / lines)
    return "\n".join(label[i:i + size] for i in range(0, len(label), size))


def _label_room(groups: list[BarGroup], box: Box, area, font_pt: float):
    """標籤要折行時，繪圖區往上縮，多出來的行才不會壓到下方圖例。"""
    extra = (_label_lines(groups, box, area, font_pt) - 1) * font_pt * 1.25 * PT
    px, py, pw, ph = area
    return px, py, pw, ph - extra / box.h


def _horizontal_labels(axis) -> None:
    """橫軸標籤固定水平（rot=0）、每個都顯示（tickLblSkip=1）：PowerPoint 放不下時會斜排截成「材料科學…」，
    或隔一個才顯示一個；標籤本身已用 _wrap_label 換好行。"""
    ax = axis._element
    tx = ax.find(qn("c:txPr"))
    body = tx.find(qn("a:bodyPr")) if tx is not None else None
    if body is not None:
        body.set("rot", "0")
        body.set("vert", "horz")
    for old in ax.findall(qn("c:tickLblSkip")):
        ax.remove(old)
    skip = _el("c:tickLblSkip", val=1)
    after = next((ax.find(qn(t)) for t in ("c:lblOffset", "c:lblAlgn", "c:auto", "c:crosses", "c:crossesAt")
                  if ax.find(qn(t)) is not None), None)
    if after is not None:
        after.addnext(skip)
    else:
        before = next((ax.find(qn(t)) for t in ("c:tickMarkSkip", "c:noMultiLvlLbl") if ax.find(qn(t)) is not None),
                      None)
        if before is not None:
            before.addprevious(skip)
        else:
            ax.append(skip)


def _bar_chart(slide, years: list[int], groups: list[BarGroup], box: Box, number_format: str,
               with_overall: bool, font_pt: float = 11, name: str = ""):
    """橫軸為各單位，每年一根柱；with_overall 時加 Overall 折線。回傳 (chart, 數值軸最大值, 繪圖區位置, 圖框)。
    縱軸依 bar_axis_basis 排除極端值，超出縱軸的柱子截在頂端（另由 _clip_labels 標實際數值）。
    單位少時圖框縮窄置中（見 _bar_layout），回傳的圖框給紅框與截斷標籤定位。"""
    decimals = len(number_format.split(".")[1]) if "." in number_format else 0
    bars = [v for g in groups for v in g.values if v is not None]
    lines = [g.overall for g in groups if with_overall and g.overall is not None]
    top, step = bar_axis(bars, lines, decimals, with_overall)
    box, area = _bar_layout(box, len(groups), any(v > top for v in bars))
    area = _label_room(groups, box, area, font_pt)
    per_line = _per_line(groups, box, area, font_pt)
    data = CategoryChartData(number_format=number_format)
    data.categories = [_wrap_label(g.label, per_line) for g in groups]
    for i, y in enumerate(years):
        data.add_series(str(y), [g.values[i] for g in groups])
    if with_overall:
        data.add_series(OVERALL_NAME, [g.overall for g in groups])
    frame = slide.shapes.add_chart(XL_CHART_TYPE.COLUMN_CLUSTERED, Emu(box.x), Emu(box.y), Emu(box.w), Emu(box.h),
                                   data)
    if name:
        frame.name = name
    c = frame.chart
    c.font.size = Pt(font_pt)
    c.font.color.rgb = GRAY
    _ea_font(c.font)
    c.has_legend = True
    c.legend.position = XL_LEGEND_POSITION.BOTTOM
    c.legend.include_in_layout = False
    c.legend.font.size = Pt(font_pt)
    plot = c.plots[0]
    plot.gap_width = BAR_GAP_WIDTH
    plot.overlap = 0
    for i, series in enumerate(list(plot.series)[:len(years)]):
        series.format.fill.solid()
        series.format.fill.fore_color.rgb = RGBColor.from_string(YEAR_COLORS[i % len(YEAR_COLORS)])
        series.format.line.fill.background()
        series.invert_if_negative = False
    value_axis = c.value_axis
    value_axis.minimum_scale, value_axis.maximum_scale, value_axis.major_unit = 0, top, step
    value_axis.has_major_gridlines = True
    value_axis.major_gridlines.format.line.color.rgb = RGBColor(0xD9, 0xD9, 0xD9)
    value_axis.format.line.fill.background()
    value_axis.tick_labels.number_format = _tick_format(step)
    value_axis.tick_labels.number_format_is_linked = False
    category_axis = c.category_axis
    category_axis.format.line.color.rgb = RGBColor(0xD9, 0xD9, 0xD9)
    category_axis.has_major_gridlines = False
    category_axis.tick_labels.font.size = Pt(font_pt)
    _horizontal_labels(category_axis)
    if with_overall:
        _overall_line(c, number_format, font_pt * 1.25)
    _manual_plot_area(c, *area)
    _chart_border(c)
    return c, top, area, box


def _tick_format(step: float) -> str:
    """刻度只顯示到間距需要的位數（0、0.2、0.4…，不是 0.00、0.20），同過往簡報。"""
    text = f"{step:.6f}".rstrip("0").rstrip(".")
    return "0." + "0" * len(text.split(".")[1]) if "." in text else "0"


def _clip_labels(slide, years: list[int], groups: list[BarGroup], box: Box, top: float, area, number_format: str,
                 font_pt: float, name: str = "") -> list[str]:
    """超出縱軸、截在頂端的柱子：在柱子正上方標實際數值（同柱子顏色、粗體）。回傳註腳用的「單位 年份 數值」。"""
    decimals = len(number_format.split(".")[1]) if "." in number_format else 0
    px, py, pw, _ = area
    band = box.w * pw / len(groups)
    bar = band / (len(years) + BAR_GAP_WIDTH / 100)
    clipped = []
    for i, g in enumerate(groups):
        for k, v in enumerate(g.values):
            if v is None or v <= top:
                continue
            center = box.x + box.w * px + band * (i + 0.5) + (k - (len(years) - 1) / 2) * bar
            w, h = band * 0.8, font_pt * PT * 1.6
            tb = slide.shapes.add_textbox(Emu(int(center - w / 2)), Emu(int(box.y + box.h * py - h)), Emu(int(w)),
                                          Emu(int(h)))
            frame = tb.text_frame
            frame.margin_left = frame.margin_right = frame.margin_top = frame.margin_bottom = 0
            frame.vertical_anchor = MSO_ANCHOR.BOTTOM
            para = frame.paragraphs[0]
            para.alignment = PP_ALIGN.CENTER
            run = para.add_run()
            run.text = f"{v:.{decimals}f}"
            run.font.size, run.font.bold = Pt(font_pt), True
            run.font.color.rgb = RGBColor.from_string(YEAR_COLORS[k % len(YEAR_COLORS)])
            _ea_font(run.font)
            if name:
                tb.name = name
            clipped.append(f"{g.label} {years[k]} 年 {run.text}")
    return clipped


def _own_frame(slide, groups: list[BarGroup], box: Box, top: float, with_overall: bool, font_pt: float,
               name: str = "", area=BAR_PLOT):
    """本系所那一組柱子＋橫軸標籤外圍的紅色圓角框（過往簡報手畫的紅框）。"""
    index = next((i for i, g in enumerate(groups) if g.is_own), None)
    if index is None or top <= 0 or len(groups) < 2:      # 圖上只有本系所時不用圈
        return None
    px, py, pw, ph = area
    band = box.w * pw / len(groups)
    left = box.x + box.w * px + band * index + band * 0.04
    values = [v for v in (*groups[index].values, groups[index].overall if with_overall else None) if v is not None]
    peak = box.y + box.h * (py + ph * (1 - min(max(values, default=0), top) / top))
    clipped = any(v is not None and v > top for v in groups[index].values)
    room = font_pt * PT * (2.6 if with_overall or clipped else 0.8)   # Overall 或截斷柱的數值標籤在上方
    y = max(int(peak - room), box.y)
    lines = _label_lines(groups, box, area, font_pt)
    bottom = box.y + box.h * (py + ph) + font_pt * PT * (1.25 * lines + 0.95)   # 包住橫軸標籤（含折行）
    shape = slide.shapes.add_shape(MSO_SHAPE.ROUNDED_RECTANGLE, Emu(int(left)), Emu(y), Emu(int(band * 0.92)),
                                   Emu(int(bottom - y)))
    shape.adjustments[0] = FRAME_RADIUS
    shape.fill.background()
    shape.line.color.rgb = RED
    shape.line.width = Pt(FRAME_WIDTH_PT)
    shape.shadow.inherit = False
    if name:
        shape.name = name
    return shape


def _highlight(run, color: str = "FFFF00") -> None:
    """文字的螢光筆底色（a:highlight），同過往簡報黃底紅字的指標說明。"""
    rpr = run._r.get_or_add_rPr()
    for el in rpr.findall(qn("a:highlight")):
        rpr.remove(el)
    hl = _el("a:highlight")
    _sub(hl, "a:srgbClr", val=color)
    anchor = next((rpr.find(qn(t)) for t in ("a:latin", "a:ea", "a:cs", "a:sym", "a:hlinkClick")
                   if rpr.find(qn(t)) is not None), None)
    if anchor is not None:
        anchor.addprevious(hl)
    else:
        rpr.append(hl)


class DeckBuilder:
    """各份簡報共用的版面基底：內容頁、封面、頁尾與長文分頁，不含任何系所專屬內容。"""

    def __init__(self, session: Session, run_id: int):
        self.session, self.run_id = session, run_id
        self.run = session.get(Run, run_id)
        self.prs = Presentation(TEMPLATE)
        self.layouts = {layout.name: layout for layout in self.prs.slide_layouts}
        self.layout = Layout(get_setting(session, "deck_layout"))
        self.page_refs: list[PageRef | None] = []           # 每張投影片的邏輯頁（封面為 None）
        self.issues: dict[int, dict[str, str]] = {}         # 投影片索引 → "類型/角色" → 放不下／字太小
        self.removed: dict[int, list[str]] = {}             # 投影片索引 → 使用者移除的 "類型/角色"

    def _box(self, page: PageRef | None, page_type: str, role: str) -> Box:
        return self.layout.box(page_type, role, page.key if page else None)

    def _issue(self, slide_index: int, role: str, fits: bool, pt: float) -> None:
        if not fits:
            self.issues.setdefault(slide_index, {})[role] = "放不下"
        elif pt < MIN_READABLE_PT:
            self.issues.setdefault(slide_index, {})[role] = "字太小"

    def _fitted_text(self, slide, role: str, text: str, box: Box, max_pt: float, min_pt: float, kind: str,
                     color=GRAY, bold=False, anchor=MSO_ANCHOR.TOP, x_pad: int = 0):
        """框內自動縮字的文字框：字級上下限乘上該類倍率，記錄放不下／字太小。"""
        scale = self.layout.scale(kind)
        width = max(box.w - 2 * x_pad, PT)
        pt, fits = _fit_pt(text, width, box.h, max_pt * scale, min_pt * scale)
        shape = _text(slide, text, box.x + x_pad, box.y, width, box.h, Pt(pt), color, bold, anchor=anchor)
        shape.name = role
        self._issue(len(self.prs.slides) - 1, role, fits, pt)
        return shape

    def _slide(self, title: str, kicker: str = "", subtitle: str = "", page: PageRef | None = None):
        """內容頁：章節標籤、標題、細線、副標。位置與字級依版面設定。
        （2026-12-08 研發處：右上角「本報告含 N 項待人工確認資料」不放進簡報，待確認只在網頁上處理）"""
        slide = self.prs.slides.add_slide(self.layouts["只有標題"])
        self.page_refs.append(page)
        index = len(self.prs.slides) - 1
        if kicker:
            box = self._box(page, "common", "kicker")
            self._fitted_text(slide, "common/kicker", kicker, box, 12, 9, "title", BLUE, True, MSO_ANCHOR.MIDDLE)
        box = self._box(page, "common", "title")
        shape = slide.shapes.title
        shape.left, shape.top, shape.width, shape.height = Emu(box.x), Emu(box.y), Emu(box.w), Emu(box.h)
        shape.name = "common/title"
        shape.text = title
        frame = shape.text_frame
        frame.word_wrap, frame.vertical_anchor = True, MSO_ANCHOR.MIDDLE
        frame.margin_left = frame.margin_right = 0
        frame.paragraphs[0].alignment = PP_ALIGN.LEFT
        scale = self.layout.scale("title")
        pt, fits = _fit_pt(title, box.w, box.h, 26 * scale, 14 * scale)
        self._issue(index, "common/title", fits, pt)
        for run in frame.paragraphs[0].runs:
            _font(run, Pt(pt), True, NAVY)
        _rect(slide, box.x, box.y + box.h + RULE_GAP, box.w, RULE_H, BLUE)
        if subtitle:
            self._fitted_text(slide, "common/subtitle", subtitle, self._box(page, "common", "subtitle"), 12, 9, "body",
                              anchor=MSO_ANCHOR.MIDDLE)
        return slide

    def _cover(self, label: str, title: str, subtitle: str):
        """封面：深藍底、白字標題；label 在標題上方，subtitle 第一行為粗體主副標，其餘為小字。"""
        slide = self.prs.slides.add_slide(self.layouts["標題投影片"])
        self.page_refs.append(None)
        fill = slide.background.fill
        fill.solid()
        fill.fore_color.rgb = NAVY
        _text(slide, label, 1000000, 1450000, 8000000, 380000, Pt(16), RGBColor(0xBD, 0xD7, 0xEE), True)
        shape = slide.shapes.title
        shape.left, shape.top, shape.width, shape.height = Emu(1000000), Emu(1900000), Emu(10200000), Emu(1700000)
        shape.text = title
        frame = shape.text_frame
        frame.word_wrap, frame.vertical_anchor = True, MSO_ANCHOR.TOP
        for para in frame.paragraphs:
            para.alignment = PP_ALIGN.LEFT
            for run in para.runs:
                _font(run, Pt(40), True, WHITE)
        _rect(slide, 1000000, 3750000, 1600000, 50000, RGBColor(0x9D, 0xC3, 0xE6))
        sub = slide.placeholders[1]
        sub.left, sub.top, sub.width, sub.height = Emu(1000000), Emu(3950000), Emu(10200000), Emu(1100000)
        sub.text = subtitle
        for i, para in enumerate(sub.text_frame.paragraphs):
            para.alignment = PP_ALIGN.LEFT
            for run in para.runs:
                _font(run, Pt(22 if i == 0 else 16), i == 0, WHITE if i == 0 else RGBColor(0xBD, 0xD7, 0xEE))

    def _drop_hidden(self):
        """移除使用者在版面編輯器裡移除的元件（排版照常計算，最後才拿掉，其他元件位置不受影響）。"""
        for index, (slide, page) in enumerate(zip(self.prs.slides, self.page_refs)):
            if page is None:
                continue
            for shape in list(slide.shapes):
                page_type, _, role = shape.name.partition("/")
                if page_type in ("common", page.type) and role in ROLES.get(page_type, {})                         and self.layout.hidden(page_type, role, page.key):
                    shape._element.getparent().remove(shape._element)
                    self.issues.get(index, {}).pop(shape.name, None)
                    if shape.name not in self.removed.setdefault(index, []):
                        self.removed[index].append(shape.name)

    def _footer(self, name: str):
        """每頁（封面除外）頁尾：細線、報告名稱、頁碼。最後統一加上才知道總頁數。"""
        self._drop_hidden()
        slides = list(self.prs.slides)
        for n, slide in enumerate(slides[1:], start=2):
            _rect(slide, MARGIN, FOOTER_RULE_Y, CONTENT_W, 9525, RGBColor(0xBF, 0xBF, 0xBF))
            _text(slide, name, MARGIN, FOOTER_Y, CONTENT_W - 1300000, FOOTER_H, Pt(9), GRAY,
                  anchor=MSO_ANCHOR.MIDDLE)
            _text(slide, f"{n} / {len(slides)}", SLIDE_W - MARGIN - 1100000, FOOTER_Y, 1100000, FOOTER_H, Pt(9),
                  GRAY, align=PP_ALIGN.RIGHT, anchor=MSO_ANCHOR.MIDDLE)

    def two_column_pages(self, title: str, kicker: str, left: tuple[str, str | None], right: tuple[str, str | None],
                         key: str = "ai_summary", page_type: str = "ai_columns", subtitle: str = ""):
        """兩欄頁：(欄名, 每行一點的文字)。字級由大往小縮到兩欄都放得下，仍放不下就分頁（續）。"""
        first = PageRef(page_type, key)
        cols = []
        for role, (head, text), color in (("left_col", left, YELLOW), ("right_col", right, BLUE)):
            box = self._box(first, page_type, role)
            head_h = min(COL_HEAD_H, box.h)          # 框很矮時色塊不超出框
            body = Box(box.x, box.y + head_h + COL_BODY_GAP, box.w, max(box.h - head_h - COL_BODY_GAP, PT))
            cols.append((f"{page_type}/{role}", head, _points(text), color, box._replace(h=head_h), body))
        scale = self.layout.scale("body")
        size, min_size = COL_MAX_PT * scale, COL_MIN_PT * scale
        while size > min_size and any(_points_height(pts, size, body.w) > body.h for _, _, pts, _, _, body in cols):
            size -= 1
        size = max(size, min_size)
        chunks = [_chunk_points(pts, size, body.w, body.h) for _, _, pts, _, _, body in cols]
        for page in range(max(len(c) for c in chunks)):
            ref = PageRef(page_type, key, page)
            slide = self._slide(title + ("（續）" if page else ""), kicker, subtitle, page=ref)
            index = len(self.prs.slides) - 1
            for (role, head, _, color, box, body), pages in zip(cols, chunks):
                _rect(slide, box.x, box.y, box.w, box.h, color).name = role
                head_box = box
                self._fitted_text(slide, role, head, head_box, 20, 12, "title", WHITE, True, MSO_ANCHOR.MIDDLE,
                                  x_pad=150000)
                points = pages[page] if page < len(pages) else []
                if points:
                    _bullet_box(slide, points, body.x, body.y, body.w, body.h, size, color).name = role
                    self._issue(index, role, _points_height(points, size, body.w) <= body.h, size)
            self._fitted_text(slide, f"{page_type}/ai_note", AI_NOTE, self._box(ref, page_type, "ai_note"), 11, 6.6,
                              "body", anchor=MSO_ANCHOR.MIDDLE)

    def ai_pages(self, title: str, kicker: str, compare_kicker: str, self_head: str, draft: "SummaryDraft"):
        """AI 總結：現況／優勢 vs 挑戰／機會；有前期時再一頁 本系所（本院）變化 vs 競爭學校變化。
        舊版只有單欄文字（沒有 challenges）時，沿用條列文字頁。"""
        no_prev = None if draft.has_baseline else "無前期資料可比較"
        if draft.challenges is None and draft.rival_changes is None:
            sections = [("總結", draft.summary)]
            if draft.comparison or no_prev:
                sections.append(("與前期比較", draft.comparison or no_prev))
            self.text_pages(title, kicker, sections, SUMMARY_MAX_PT, SUMMARY_MIN_PT, key="text_summary")
            return
        self.two_column_pages(title, kicker, ("現況／優勢", draft.summary), ("挑戰／機會", draft.challenges),
                              key="ai_summary")
        if draft.comparison or draft.rival_changes:
            period = draft.baseline_period
            self.two_column_pages(f"{title}：與前期比較", compare_kicker, (self_head, draft.comparison),
                                  ("競爭學校變化", draft.rival_changes), key="ai_compare",
                                  page_type="ai_compare" if period else "ai_columns",
                                  subtitle=f"前期：{period}" if period else "")
        elif no_prev:
            self.text_pages(f"{title}：與前期比較", compare_kicker, [("與前期比較", no_prev)],
                            SUMMARY_MAX_PT, SUMMARY_MIN_PT, key="text_compare")

    def text_pages(self, title: str, kicker: str, sections: list[tuple[str, str]],
                   max_pt: float = TEXT_MAX_PT, min_pt: float = TEXT_MIN_PT, key: str = "text_summary"):
        """文字頁：每節（小標, 內文）由上往下排；字級由 max_pt 往下縮到 min_pt，仍放不下就以段落為界分頁。"""
        box = self._box(PageRef("text", key), "text", "body")
        scale = self.layout.scale("body")
        max_pt, min_pt = max_pt * scale, min_pt * scale
        size = max_pt
        while True:
            pages = _paginate(sections, size, box.h, box.w)
            if len(pages) == 1 or size <= min_pt:
                break
            size -= 0.5
        if size < min_pt:
            size = min_pt
            pages = _paginate(sections, size, box.h, box.w)
        for i, blocks in enumerate(pages):
            slide = self._slide(title + ("（續）" if i else ""), kicker, page=PageRef("text", key, i))
            y = box.y
            for head, text in blocks:
                pt = size + 2 if head else size
                height = _block_height(text, pt, box.w)
                _text(slide, text, box.x, y, box.w, height, Pt(pt), NAVY if head else GRAY, head).name = "text/body"
                y += height + (HEAD_GAP if head else SECTION_GAP)
            self._issue(len(self.prs.slides) - 1, "text/body", y - SECTION_GAP <= box.y + box.h, size)


class ReportBuilder(DeckBuilder):
    def __init__(self, session: Session, run_id: int, ncu_dept: str, ai_text: "SummaryDraft | None" = None):
        super().__init__(session, run_id)
        self.ncu_dept, self.ai_text = ncu_dept, ai_text
        self.notes = json.loads(self.run.notes_json or "{}")
        unit = next(u for u in units_of(session, self.run.mapping_version_id)
                    if is_ncu(u.school) and u.ncu_dept == ncu_dept)
        self.unit_id, self.college = unit.id, unit.ncu_college or ""
        self.period = f"{self.run.period_from}-{self.run.period_to}"
        self.years = self.run.period_to - self.run.period_from + 1
        self.funding = funding_table(session, self.run, self.college)
        self.trends = bool(get_setting(session, "report_trends"))
        self.trend_style = "bar" if get_setting(session, "report_trend_chart") == "bar" else "line"
        # 有經分表資料時，第 I 部分是計畫經費；有逐年趨勢時插在各指標之後、AI 總結之前
        chapters = [*(["funding"] if self.funding.has_data else []), "summary", "detail",
                    *(["trend"] if self.trends else []), "ai"]
        self.numbers = dict(zip(chapters, ("I", "II", "III", "IV", "V")))
        self.text = ReportText(get_setting(session, "report_text"),
                               report_values(session, self.run, ncu_dept, self.college, self.funding))
        # 網頁 AI 總結分頁按過「把圖表放進簡報」的圖片（瀏覽器轉好的 PNG）
        self.chart_images = [(r.title, r.png) for r in chart_images.images(session, run_id, ncu_dept)]

    # ---- 共用 ----
    def _page(self, key: str, chapter: str, suffix: str = "", page_type: str = "indicator", part: int = 0):
        """依設定的文字建立內容頁：標題、章節標籤與副標都來自 report_text。"""
        kicker = f"{self.numbers[chapter]}. {self.text.kicker(chapter)}"
        return self._slide(self.text.title(key) + suffix, kicker, self.text.field(key, "subtitle"),
                           PageRef(page_type, key, part))

    def _here(self, role: str) -> tuple[str, Box]:
        """目前這張投影片（最後一張）上某角色的框，回傳 ("類型/角色", 框)。"""
        page = self.page_refs[-1]
        return f"{page.type}/{role}", self._box(page, page.type, role)

    def _notes(self, slide, formula: str | None, notes: str | None):
        """底部：左邊是計算方式（第一行粗體藍字），右邊是資料註腳；沒有內容的不顯示。"""
        if formula:
            role, box = self._here("formula")
            shape = self._fitted_text(slide, role, formula, box, 10.5, 8, "body")
            for run in shape.text_frame.paragraphs[0].runs:
                _font(run, bold=True, color=NAVY)
        if notes:
            role, box = self._here("notes")
            self._fitted_text(slide, role, notes, box, 9.5, 8, "body")

    def _bottom(self, slide, key: str, warnings: list[str] | None = None):
        """底部：內容來自 report_text，清空的欄位不顯示。"""
        formula = self.text.field(key, "formula")
        notes = "\n".join(filter(None, [self.text.field(key, "notes"), *(warnings or [])]))
        self._notes(slide, "計算方式\n" + formula if formula else None, notes)

    def _label(self, slide, side: str, text: str):
        """表格名稱：左側藍色短條＋粗體字。"""
        role, box = self._here(f"{side}_label")
        _rect(slide, box.x, box.y + 70000, 50000, max(box.h - 140000, PT), BLUE).name = role
        self._fitted_text(slide, role, text, Box(box.x + 120000, box.y, max(box.w - 120000, PT), box.h), 15, 9,
                          "title", NAVY, True, MSO_ANCHOR.MIDDLE)

    def _pair(self, slide, render, indicator_id: str, sort_by: str | None = None, header_rows=1, merges=()):
        """左：對標學校比較；右：院內系所比較。render(table) 回傳含表頭的列；兩表用同一字級，本系所列標紅。
        兩表各自依自己的框排版。"""
        tables = []
        for side, comparison, key, label in (
                ("left", "benchmark", self.ncu_dept, "對標學校比較"),
                ("right", "college", self.college, f"{self.college}內系所比較")):
            table = indicator_table(self.session, self.run_id, comparison, key, indicator_id, sort_by)
            if table.rows:
                if table.ranking_coverage:
                    label = f"{label}（{table.ranking_coverage}）"
                red = [header_rows + i for i, r in enumerate(table.rows) if r.unit_id == self.unit_id]
                role, box = self._here(f"{side}_table")
                tables.append((side, label, render(table), red, role, box))
        sizes = _sizes(self.layout.scale("table"))
        size = min((_fit(rows, header_rows, merges, box.w, box.h, sizes).size for _, _, rows, _, _, box in tables),
                   default=sizes[0])
        index = len(self.prs.slides) - 1
        for side, label, rows, red, role, box in tables:
            self._label(slide, side, label)
            fit = _table(slide, rows, box.x, box.y, box.w, box.h, header_rows, merges, red,
                         sizes=[s for s in sizes if s <= size], name=role)
            self._issue(index, role, fit.ok, fit.size)

    # ---- 各頁 ----
    def cover(self):
        """封面：深藍底、白字標題，下方為報告期間與產出日期。"""
        self._cover("員額小組論文資料", f"{NCU_SHEET}{self.college}-\v{self.ncu_dept}",
                    f"{self.period} 論文表現分析\n{date.today().strftime('%Y/%m/%d')}")

    def toc(self):
        slide = self._slide("目錄", page=PageRef("toc", "toc"))
        chapters = ["summary", "detail"]
        if self.funding.has_data:
            chapters.insert(0, "funding")
        sections = [f"{self.numbers[c]}. {self.text.field(c, 'name')}" for c in chapters]
        if self.trends:
            sections.append(f"{self.numbers['trend']}. {TREND_CHAPTER}")
        if self.ai_text or self.chart_images:
            sections.append(f"{self.numbers['ai']}. 總結與建議")
        # (文字, 是否為章, 前距)：本系所各指標那一節列出各指標（趨勢、AI 章在其後）
        lines = []
        for i, section in enumerate(sections):
            lines.append((section, True, 14 if i else 0))
            if i == len(chapters) - 1:
                lines += [(f"・{self.text.toc_line(key)}", False, 4) for key in INDICATOR_KEYS]
        page = self.page_refs[-1]
        box = self._box(page, "toc", "body")
        scale = self.layout.scale("body")
        factor = scale

        def height(f):
            total = 0
            for text, head, gap in lines:
                pt = (20 if head else 15) * f
                width = box.w - (0 if head else LEVEL_INDENT)
                total += math.ceil(_em(text) * pt * PT / max(width, 1)) * pt * PT * LINE + gap * f * PT
            return total + TEXT_INSETS

        while factor > TOC_MIN * scale and height(factor) > box.h:
            factor = max(factor * 0.95, TOC_MIN * scale)
        shape = slide.shapes.add_textbox(Emu(box.x), Emu(box.y), Emu(box.w), Emu(box.h))
        shape.name = "toc/body"
        frame = shape.text_frame
        frame.word_wrap = True
        for i, (text, head, gap) in enumerate(lines):
            para = frame.paragraphs[0] if i == 0 else frame.add_paragraph()
            if not head:
                para.level = 1
            para.space_before = Pt(_half(gap * factor))
            run = para.add_run()
            _font(run, Pt(_half((20 if head else 15) * factor)), head, NAVY if head else GRAY)
            run.text = text
        self._issue(len(self.prs.slides) - 1, "toc/body", height(factor) <= box.h, _half(15 * factor))

    def funding_page(self):
        """範例第 3 頁：學院各系所國科會及產學計畫經費年平均（資料來自經分表），本系所列標紅。"""
        t = self.funding
        n = len(t.years)
        slide = self._page("funding", "funding", page_type="funding")
        # 表頭附公式代號、手動分兩行，窄欄才不會被擠成一字一行
        rows = [["系所", "國科會\n件數" + ("\n(年平均)" if n > 1 else ""), "國科會\n年平均 (A)", "產學\n年平均 (B)",
                 "加總\n(C=A+B)", f"{t.teacher_label}\n(D)", f"師均經費\n({t.per_faculty_header})"]]
        red = []
        for r in t.rows:
            if r.unit_id == self.unit_id:
                red.append(len(rows))
            rows.append([r.ncu_dept, count_text(r.nstc_count_avg), money(r.nstc_avg), money(r.industry_avg),
                         money(r.total_avg), _teachers(r), money(r.per_faculty)])
        # 固定欄寬比例：自動分配會把只有數字的件數欄擠得太窄
        role, box = self._here("table")
        fit = _table(slide, rows, box.x, box.y, box.w, box.h, red_rows=red,
                     sizes=_sizes(self.layout.scale("table"), FONT_SIZES[0]), row_max=FUNDING_ROW_MAX,
                     ratios=FUNDING_COLS, name=role)
        self._issue(len(self.prs.slides) - 1, role, fit.ok, fit.size)
        self._bottom(slide, "funding", funding_warnings(t))

    def summary(self):
        highlight = int(get_setting(self.session, "rank_highlight_top"))
        header = [["單位", "對外/對內項目", "優質期刊", f"{self.years}年論文被引次數", "", "", "", "國際合著篇數 (師均)"],
                  ["", "", "Q1師均", "Top1%篇數 (師均)", "Top10%篇數 (師均)", "FWCI", "平均論文被引次數", ""]]
        merges = [((0, 0), (1, 0)), ((0, 1), (1, 1)), ((0, 3), (0, 6)), ((0, 7), (1, 7))]
        box = self.layout.box("summary", "table", "summary")       # 續頁與第一頁共用設定
        sizes = _sizes(self.layout.scale("table"))

        def body(summaries):
            rows, red = [], set()
            for s in summaries:
                label = f"對標學校: {s.group_size}間" if s.comparison == "benchmark" else f"{self.college}內"
                for c, v in enumerate(s.ranks.values(), start=2):
                    if v is not None and v <= highlight:
                        red.add((len(header) + len(rows), c))
                rows.append([s.dept_label, label, *(s.rank_label(i) for i in s.ranks)])
            return header + rows, red

        # 系所多到一頁放不下時分頁，同一系所的對標/院內兩列不拆開
        pages = [[]]
        for _, group in groupby(summary_table(self.session, self.run_id, self.college), key=lambda s: s.dept_label):
            group = list(group)
            if pages[-1] and not _fit(body(pages[-1] + group)[0], 2, merges, box.w, box.h, sizes).ok:
                pages.append(group)
            else:
                pages[-1] += group
        for i, page in enumerate(pages):
            slide = self._page("summary", "summary", "（續）" if i else "", page_type="summary", part=i)
            rows, red = body(page)
            fit = _table(slide, rows, box.x, box.y, box.w, box.h, 2, merges, red_cells=red, sizes=sizes,
                         name="summary/table")
            self._issue(len(self.prs.slides) - 1, "summary/table", fit.ok, fit.size)
            self._bottom(slide, "summary")

    def pubs(self):
        n = self.years
        slide = self._page("pubs", "detail")

        def render(t: IndicatorTable):
            total = {r.unit_id: r for r in indicator_table(self.session, self.run_id, t.comparison, t.key,
                                                           "total").rows}
            denominator = "教師\n人年(C)" if self.run.uses_teacher_years else "單年\n教師數(C)"
            rate = "師均（篇／人年）" if self.run.uses_teacher_years else "師均"
            rows = [["單位", "Q1", "總計", denominator, rate, ""],
                    ["", f"{n}年總數\n(A)", f"{n}年總數\n(B)", "", "Q1\n(A/C)", "總計\n(B/C)"]]
            for r in t.rows:
                tot = total[r.unit_id]
                rows.append([_label(r, t.comparison), _count(r.raw), _count(tot.raw), _teachers(r), fmt(r.value),
                             fmt(tot.value)])
            return rows

        merges = [((0, 0), (1, 0)), ((0, 3), (1, 3)), ((0, 4), (0, 5))]
        self._pair(slide, render, "q1", sort_by="q1", header_rows=2, merges=merges)
        self._bottom(slide, "pubs")

    def count_page(self, indicator_id: str):
        n = self.years
        slide = self._page(indicator_id, "detail")

        def render(t: IndicatorTable):
            rate = "師均（篇／人年）" if self.run.uses_teacher_years else "師均"
            return [["單位", f"{n}年篇數\n(A)", f"{self.run.publication_teacher_label}\n(B)", f"{rate}\n(A/B)"],
                    *([_label(r, t.comparison), _count(r.raw), _teachers(r), fmt(r.value)] for r in t.rows)]

        self._pair(slide, render, indicator_id)
        self._bottom(slide, indicator_id)

    def value_page(self, indicator_id: str, header: str):
        slide = self._page(indicator_id, "detail")

        def render(t: IndicatorTable):
            return [["單位", header], *([_label(r, t.comparison), fmt(r.value)] for r in t.rows)]

        self._pair(slide, render, indicator_id)
        self._bottom(slide, indicator_id)

    def trend_page(self, indicator_id: str):
        """逐年趨勢：左邊對標學校、右邊院內系所，各一張 PowerPoint 原生線圖（可在 PowerPoint 裡改色、加標註）。"""
        ind = BY_ID[indicator_id]
        kicker = f"{self.numbers['trend']}. {self.ncu_dept}{TREND_CHAPTER}"
        slide = self._slide(f"{ind.label}{TREND_CHAPTER}", kicker,
                            f"{self.period}　{trend_label(ind)}　{importance_note(ind)}",
                            PageRef("trend", f"trend:{indicator_id}"))
        empty = []
        for side, comparison, key, label in (
                ("left", "benchmark", self.ncu_dept, "對標學校比較"),
                ("right", "college", self.college, f"{self.college}內系所比較")):
            chart = trend_chart(self.session, self.run_id, comparison, key, indicator_id, self.explainer,
                                own_unit_id=self.unit_id)
            if not chart.series:
                continue
            self._label(slide, side, label)
            empty += [s.label for s in chart.series if all(v is None for v in s.values.values())]
            role, box = self._here(f"{side}_chart")
            _line_chart(slide, chart, box, _half(11 * self.layout.scale("table")), role)
        formula = ("計算方式\n" + ("依出版年分組，該年有 FWCI 論文的平均" if ind.aggregate == "mean"
                                    else f"依出版年分組，每年{ind.label}的篇數（未除以教師數）"))
        notes = [f"註：{RECENT_NOTE}"] if indicator_id in CITATION_BASED else []
        if empty:
            notes.append(f"無資料（未列入圖中）：{'、'.join(dict.fromkeys(empty))}")
        notes.append(f"資料來源 Scopus、SciVal，資料取得日期 {self.notes.get('data_date', '')}；以論文出版年分年。")
        self._notes(slide, formula, "\n".join(notes))

    def trend_bar_pages(self, indicator_id: str):
        """逐年趨勢（直條圖版）：一頁一張全寬圖，對標學校、院內系所各一頁。"""
        ind = BY_ID[indicator_id]
        kicker = f"{self.numbers['trend']}. {self.ncu_dept}{TREND_CHAPTER}"
        mean = ind.aggregate == "mean"
        number_format = "0.00" if mean else "0"
        # 對標比較的橫軸只寫校名（字太多會擠），標題寫出系所名，依所選系所自動帶入
        for comparison, key, prefix in (("benchmark", self.ncu_dept, f"對標學校{self.ncu_dept}"),
                                        ("college", self.college, f"{self.college}內系所")):
            chart = trend_chart(self.session, self.run_id, comparison, key, indicator_id, self.explainer,
                                own_unit_id=self.unit_id)
            if not chart.series:
                continue
            page = PageRef("trend_bar", f"trend_bar:{indicator_id}:{comparison}")
            slide = self._slide(f"{prefix}{self.period} {ind.label}", kicker,
                                f"{self.period}　{trend_label(ind)}", page)
            note = "　".join(f"※{RANKING_TEXT[r]}" for r in ind.rankings)
            if note:
                role, box = self._here("note")
                shape = self._fitted_text(slide, role, note, box, 16, 10, "body", RED, anchor=MSO_ANCHOR.TOP)
                for para in shape.text_frame.paragraphs:
                    for run in para.runs:
                        _highlight(run)
            rows = indicator_table(self.session, self.run_id, comparison, key, indicator_id).rows
            overall = {r.unit_id: r.value for r in rows} if mean else {}
            series = [s for s in chart.series if any(v is not None for v in s.values.values())]
            empty = [s.label for s in chart.series if s not in series]
            groups = [BarGroup(s.label, s.is_ncu, [None if s.values[y] is None else float(s.values[y])
                                                   for y in chart.years],
                               None if overall.get(s.unit_id) is None else float(overall[s.unit_id]))
                      for s in series]
            role, box = self._here("chart")
            font_pt = 11 * self.layout.scale("table")
            clipped = []
            if groups:
                _, top, area, box = _bar_chart(slide, chart.years, groups, box, number_format, mean, font_pt, role)
                clipped = _clip_labels(slide, chart.years, groups, box, top, area, number_format, font_pt, role)
                _own_frame(slide, groups, box, top, mean, font_pt, role, area)
            formula = ("計算方式\n" + ("柱：依出版年分組，該年有 FWCI 論文的平均；Overall：整個期間的 FWCI"
                                        if mean else f"依出版年分組，每年{ind.label}的篇數（未除以教師數）"))
            notes = [f"註：{RECENT_NOTE}"] if indicator_id in CITATION_BASED else []
            if empty:
                notes.append(f"無資料（未列入圖中）：{'、'.join(empty)}")
            if clipped:
                notes.append(f"數值特別大、超出縱軸的柱子截在頂端，上方標實際數值：{'、'.join(clipped)}。")
            notes.append(f"資料來源 Scopus、SciVal，資料取得日期 {self.notes.get('data_date', '')}；以論文出版年分年。")
            self._notes(slide, formula, "\n".join(notes))

    @cached_property
    def explainer(self) -> Explainer:
        """各趨勢頁共用，逐篇資料只載入一次。"""
        return Explainer(self.session, self.run_id)

    def ai_page(self):
        """最後一章：Claude 產生的總結（兩欄）與前期比較（無前期資料時明說）。"""
        kicker = f"{self.numbers['ai']}. 總結與建議"
        self.ai_pages(f"{self.ncu_dept}總結與建議", kicker, kicker, "本系所變化", self.ai_text)

    def chart_image_pages(self):
        """AI 圖表分析的圖片（本身已含頁首標題與 AI 註記）：一頁一張，置中放在頁尾細線上方，維持 16:9。
        不屬於任何可編輯的版面（page_refs 為 None），版面編輯器不列出。"""
        for title, png in self.chart_images:
            slide = self.prs.slides.add_slide(self.layouts["空白"])
            self.page_refs.append(None)
            h = CHART_IMAGE_BOTTOM - CHART_IMAGE_TOP
            w = h * 16 // 9
            pic = slide.shapes.add_picture(io.BytesIO(png), Emu((SLIDE_W - w) // 2), Emu(CHART_IMAGE_TOP), Emu(w),
                                           Emu(h))
            pic.name = f"AI 圖表分析：{title}"
            pic.line.color.rgb = RGBColor(0xD9, 0xD9, 0xD9)
            pic.line.width = Emu(9525)

    def compose(self) -> Deck:
        self.cover()
        self.toc()
        if self.funding.has_data:
            self.funding_page()
        self.summary()
        self.pubs()
        self.count_page("top1")
        self.count_page("top10")
        self.value_page("fwci", "FWCI")
        self.value_page("avg_citations", "平均論文被引次數(排除自我引用)")
        self.count_page("intl_collab")
        if self.trends:
            for indicator_id in TREND_INDICATORS:
                if self.trend_style == "bar":
                    self.trend_bar_pages(indicator_id)
                else:
                    self.trend_page(indicator_id)
        if self.ai_text:
            self.ai_page()
        self.chart_image_pages()
        self._footer(f"{NCU_SHEET} {self.college} {self.ncu_dept}｜{self.period} 論文表現分析")
        return self.prs

    def build(self, out_path: Path) -> Path:
        out_path.parent.mkdir(parents=True, exist_ok=True)
        self.compose().save(out_path)
        return out_path


def build_dept_report(session: Session, run_id: int, ncu_dept: str, out_path: Path,
                      ai_text: "SummaryDraft | None" = None) -> Path:
    return ReportBuilder(session, run_id, ncu_dept, ai_text).build(out_path)


def report_filename(session: Session, run_id: int, ncu_dept: str) -> str:
    b = ReportBuilder(session, run_id, ncu_dept)
    return f"{b.period}{b.college}{b.ncu_dept}論文表現分析.pptx"
