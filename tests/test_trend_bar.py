"""逐年趨勢的直條圖樣式（研發處過往簡報「對標學校2021-2025 論文FWCI」）：組合圖、紅框、預覽、設定。"""

from pptx import Presentation
from pptx.chart.plot import BarPlot, LinePlot
from pptx.enum.shapes import MSO_SHAPE
from pptx.oxml.ns import qn

from app.db.settings_store import set_setting
from app.reports.pptx_report import (BAR_PLOT, BAR_PLOT_CLIPPED, FRAME_RADIUS, OVERALL_NAME, RED, YEAR_COLORS, BarGroup,
                                     _bar_chart, _clip_labels, _own_frame, _tick_format,
                                     build_dept_report)
from app.reports.deck_layout import DEFAULT_LAYOUT
from app.reports.slide_preview import deck_preview
from app.reports.tables import indicator_table
from app.reports.trends import TREND_INDICATORS, bar_axis, bar_axis_basis, trend_chart
from app.reports.trends import nice_axis as _nice_axis
from tests.test_pptx_report import boxes, texts_on

DEPT = "資訊管理學系"


def build(session, run, tmp_path):
    set_setting(session, "report_trends", True)
    set_setting(session, "report_trend_chart", "bar")
    return Presentation(build_dept_report(session, run.id, DEPT, tmp_path / "r.pptx"))


def trend_slides(p):
    return list(p.slides)[9:]


def test_nice_axis():
    assert _nice_axis(1.87, 2) == (2.0, 0.2)          # 同過往簡報 FWCI 圖：0～2、每格 0.2
    top, step = _nice_axis(46, 0)
    assert step == 5 and top == 50
    assert _nice_axis(0, 0) == (1, 1)


async def test_bar_pages_one_chart_per_comparison(session, done_run, tmp_path):
    p = build(session, done_run, tmp_path)
    slides = trend_slides(p)
    assert len(slides) == 2 * len(TREND_INDICATORS)     # 對標學校、院內系所各一頁
    first = texts_on(slides[0])
    assert "III. 資訊管理學系逐年趨勢" in first and "對標學校資訊管理學系2021-2025 論文總篇數" in first
    assert "管理學院內系所2021-2025 論文總篇數" in texts_on(slides[1])
    for slide in slides:
        charts = [s.chart for s in slide.shapes if s.has_chart]
        assert len(charts) == 1
        bar = charts[0].plots[0]
        assert isinstance(bar, BarPlot) and bar.gap_width == 219
        assert [s.name for s in bar.series] == ["2021", "2022", "2023", "2024", "2025"]
        assert [str(s.format.fill.fore_color.rgb) for s in bar.series] == list(YEAR_COLORS[:5])


async def test_bar_values_are_trend_transposed(session, done_run, tmp_path):
    p = build(session, done_run, tmp_path)
    slide = trend_slides(p)[2 * TREND_INDICATORS.index("total")]
    chart = next(s.chart for s in slide.shapes if s.has_chart)
    expected = trend_chart(session, done_run.id, "benchmark", DEPT, "total")
    # 橫軸只寫校名，系所名寫在標題
    assert list(chart.plots[0].categories) == [s.label for s in expected.series]
    for i, year in enumerate(expected.years):
        assert list(chart.plots[0].series[i].values) == [float(s.values[year]) for s in expected.series]


async def test_college_bar_keeps_dept_names(session, done_run, tmp_path):
    p = build(session, done_run, tmp_path)
    slide = trend_slides(p)[2 * TREND_INDICATORS.index("total") + 1]
    chart = next(s.chart for s in slide.shapes if s.has_chart)
    expected = trend_chart(session, done_run.id, "college", "管理學院", "total")
    drawn = [s.label for s in expected.series if any(v is not None for v in s.values.values())]
    assert list(chart.plots[0].categories) == drawn        # 院內比較只寫系所名


async def test_fwci_has_overall_line_with_labels(session, done_run, tmp_path):
    p = build(session, done_run, tmp_path)
    slide = trend_slides(p)[2 * TREND_INDICATORS.index("fwci")]
    chart = next(s.chart for s in slide.shapes if s.has_chart)
    plots = list(chart.plots)
    assert [type(x) for x in plots] == [BarPlot, LinePlot]
    overall = plots[1].series[0]
    assert overall.name == OVERALL_NAME
    table = indicator_table(session, done_run.id, "benchmark", DEPT, "fwci")
    assert list(overall.values) == [None if r.value is None else float(r.value) for r in table.rows]
    assert overall._element.find(f"{qn('c:dLbls')}/{qn('c:showVal')}").get("val") == "1"
    # 直條與折線共用同一組座標軸
    area = chart._chartSpace.find(qn("c:chart")).find(qn("c:plotArea"))
    ax = [[a.get("val") for a in area.find(qn(t)).findall(qn("c:axId"))] for t in ("c:barChart", "c:lineChart")]
    assert ax[0] == ax[1]
    # 篇數類沒有 Overall 線
    total = next(s.chart for s in trend_slides(p)[0].shapes if s.has_chart)
    assert len(list(total.plots)) == 1


async def test_own_unit_framed_and_note_highlighted(session, done_run, tmp_path):
    p = build(session, done_run, tmp_path)
    for slide in trend_slides(p):
        frames = [s for s in slide.shapes if s.shape_type == 1 and s.auto_shape_type == MSO_SHAPE.ROUNDED_RECTANGLE]
        assert len(frames) == 1 and frames[0].line.color.rgb == RED
        note = next(s for s in slide.shapes if s.name == "trend_bar/note")
        runs = [r for para in note.text_frame.paragraphs for r in para.runs]
        assert runs and all(r._r.find(f"{qn('a:rPr')}/{qn('a:highlight')}") is not None for r in runs)
        assert all(r.font.color.rgb == RED for r in runs)


def test_frame_wraps_own_group():
    box = DEFAULT_LAYOUT["trend_bar"]["chart"]
    groups = [BarGroup(n, n == "中央", v, o) for n, v, o in
              [("清華", [0.85, 1.87], 1.11), ("中央", [0.58, 1.01], 0.76), ("中興", [0.65, 0.43], 0.61)]]
    prs = Presentation()
    slide = prs.slides.add_slide(prs.slide_layouts[6])
    _, top, area, box = _bar_chart(slide, [2021, 2022], groups, box, "0.00", True)
    assert area[1::2] == BAR_PLOT[1::2]                      # 沒有極端值，不截斷（三組，寬度縮窄置中）
    frame = _own_frame(slide, groups, box, top, True, 11, area=area)
    assert frame.adjustments[0] == FRAME_RADIUS and frame.line.width.pt == 2
    px, py, pw, ph = area
    band = box.w * pw / 3
    group_left = box.x + box.w * px + band
    assert group_left <= frame.left and frame.left + frame.width <= group_left + band
    plot_bottom = box.y + box.h * (py + ph)
    peak = box.y + box.h * (py + ph * (1 - 1.01 / top))
    assert frame.top < peak and frame.top + frame.height > plot_bottom


async def test_bar_slides_inside_slide(session, done_run, tmp_path):
    p = build(session, done_run, tmp_path)
    for slide in trend_slides(p):
        for name, x0, y0, x1, y1 in boxes(slide):
            assert 0 <= x0 and 0 <= y0 and x1 <= p.slide_width and y1 <= p.slide_height, name


async def test_bar_preview(session, done_run, tmp_path):
    p = build(session, done_run, tmp_path)
    slides = deck_preview(p)
    fwci = slides[9 + 2 * TREND_INDICATORS.index("fwci")]
    chart = next(i for i in fwci.items if i["kind"] == "chart")
    assert chart["bars"] and chart["lines"] and chart["lines"][0]["labels"]
    assert {d["kind"] for d in chart["legend"]} == {"bar", "line"}
    assert any("border:" in i["style"] for i in fwci.items if i["kind"] == "box")         # 紅框
    note = [i for i in fwci.items if i["kind"] == "text" and "background:#FFFF00" in str(i["paras"])]
    assert note


async def test_line_style_unchanged_by_default(session, done_run, tmp_path):
    set_setting(session, "report_trends", True)
    p = Presentation(build_dept_report(session, done_run.id, DEPT, tmp_path / "r.pptx"))
    assert len(trend_slides(p)) == len(TREND_INDICATORS)
    assert all(not any(isinstance(x, BarPlot) for s in slide.shapes if s.has_chart for x in s.chart.plots)
               for slide in trend_slides(p))


def test_chart_style_toggle(client, web_done_run):
    text = client.get(f"/runs/{web_done_run}", params={"ind": "trend"}).text
    assert 'value="line" class="active"' in text and "trend-chart bar" not in text   # 預設線圖
    r = client.post(f"/runs/{web_done_run}/report-trend-chart?grp=1", data={"report_trend_chart": "bar"},
                    follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"].endswith("ind=trend&grp=1")
    text = client.get(f"/runs/{web_done_run}", params={"ind": "trend"}).text
    assert 'value="bar" class="active"' in text
    assert text.count('class="trend-chart bar"') == len(TREND_INDICATORS)              # 網頁也改畫直條圖
    assert "Overall" in text and 'stroke="#ff0000"' in text                             # FWCI 的 Overall 線、本系所紅框
    client.post(f"/runs/{web_done_run}/report-trend-chart", data={"report_trend_chart": "weird"})
    assert 'value="line" class="active"' in client.get(f"/runs/{web_done_run}", params={"ind": "trend"}).text


def test_bar_svg_old_deck_layout():
    from decimal import Decimal

    from app.reports.trends import Series, TrendChart
    from app.web.trend_svg import YEAR_COLORS, bar_svg

    chart = TrendChart("fwci", "benchmark", "x", [2021, 2022], [
        Series(1, "清華", False, {2021: Decimal("0.85"), 2022: Decimal("1.87")}),
        Series(2, "中央", True, {2021: Decimal("0.58"), 2022: Decimal("1.01")}),
        Series(3, "空", False, {2021: None, 2022: None})])
    svg = str(bar_svg(chart, {1: Decimal("1.11"), 2: Decimal("0.76"), 3: None}))
    assert svg.count("<rect") >= 4 + 1                  # 2 校 × 2 年的柱＋紅框
    assert YEAR_COLORS[0] in svg and YEAR_COLORS[1] in svg
    assert ">1.11<" in svg and ">0.76<" in svg and "空" not in svg


def test_bar_axis_basis_ignores_single_outlier():
    bars = [1.1, 0.6, 19.23, 0.8, 0.5, 1.6, 1.0, 0.9, 1.2, 0.7]
    assert bar_axis_basis(bars, [4.56, 1.3, 0.9]) == 4.56 * 1.15     # Overall 點一律涵蓋，上方留標籤空間
    assert bar_axis_basis(bars, []) == 1.6
    assert bar_axis_basis([2.15, 0.84, 0.68, 0.62, 0.5], [0.87, 0.5]) == 2.15   # 截了也省不多，照實畫
    assert bar_axis_basis([4.71, 2.92, 2.57, 1.2, 0.8], []) == 4.71   # 偏高但不是孤立尖峰，照實畫
    assert bar_axis_basis([11.34, 4.15, 3.0, 2.5], []) == 4.15         # 只截孤立的那根
    assert bar_axis_basis([11.34, 4.15, 1.2, 0.9], [2.0]) == 2.0 * 1.15  # 兩根都是尖峰都截，Overall 留空間
    assert bar_axis_basis([9.0, 4.0, 3.9], []) == 9.0                  # 截了只省 2.25 倍，照實畫
    assert bar_axis_basis([9, 8, 7, 6, 1, 1], []) == 9                 # 只有一根在下面不算尖峰
    assert bar_axis_basis([], [0.8]) == 0.8 and bar_axis_basis([0, 0], []) == 0


def test_count_bars_never_clipped():
    assert bar_axis([179, 175, 40, 30, 12], [], 0, clip=False) == (180, 20)
    assert bar_axis([55, 4, 3], [], 0, clip=False)[0] >= 55


def test_tick_format():
    assert [_tick_format(s) for s in (0.2, 0.5, 1, 5, 0.05, 10)] == ["0.0", "0.0", "0", "0", "0.00", "0"]


def test_outlier_bar_clipped_and_labelled():
    box = DEFAULT_LAYOUT["trend_bar"]["chart"]
    groups = [BarGroup("清華", False, [1.1, 19.23], 4.56), BarGroup("中央", True, [0.8, 1.0], 0.89),
              BarGroup("中興", False, [1.6, 0.9], 1.19), BarGroup("成大", False, [0.7, 1.2], 0.92)]
    prs = Presentation()
    slide = prs.slides.add_slide(prs.slide_layouts[6])
    chart, top, area, box = _bar_chart(slide, [2022, 2023], groups, box, "0.00", True)
    assert top == 6 and area[1::2] == BAR_PLOT_CLIPPED[1::2]
    assert chart.value_axis.maximum_scale == 6 and chart.value_axis.tick_labels.number_format == "0"
    assert list(chart.plots[0].series[1].values)[0] == 19.23           # 內嵌資料保留實際數值
    assert _clip_labels(slide, [2022, 2023], groups, box, top, area, "0.00", 11) == ["清華 2023 年 19.23"]
    label = next(s for s in slide.shapes if s.has_text_frame and s.text_frame.text == "19.23")
    assert label.top + label.height <= box.y + box.h * area[1] + 1     # 在繪圖區上方
    frame = _own_frame(slide, groups, box, top, True, 11, area=area)
    assert frame.top >= box.y


async def test_bar_preview_overall_keeps_two_decimals(session, done_run, tmp_path):
    p = build(session, done_run, tmp_path)
    fwci = deck_preview(p)[9 + 2 * TREND_INDICATORS.index("fwci")]
    chart = next(i for i in fwci.items if i["kind"] == "chart")
    assert all(len(t["text"].split(".")[1]) == 2 for t in chart["lines"][0]["labels"])


def test_web_bar_svg_clips_outlier():
    from decimal import Decimal as D

    from app.reports.trends import Series, TrendChart
    from app.web.trend_svg import bar_svg

    def s(i, label, a, b, own=False):
        return Series(i, label, own, {2022: D(a), 2023: D(b)})
    chart = TrendChart("fwci", "benchmark", "x", [2022, 2023],
                       [s(1, "清華", "1.1", "19.23"), s(2, "中央", "0.8", "1.0", True), s(3, "中興", "1.6", "0.9")])
    svg = str(bar_svg(chart, {1: D("4.56"), 2: D("0.89"), 3: D("1.19")}))
    assert 'class="clip-label"' in svg and ">19.23</text>" in svg
    assert ">6</text>" in svg and ">20</text>" not in svg                    # 縱軸到 6，不被 19.23 撐到 20
    assert 'rx="6"' in svg


def test_chart_area_has_square_grey_border():
    box = DEFAULT_LAYOUT["trend_bar"]["chart"]
    prs = Presentation()
    slide = prs.slides.add_slide(prs.slide_layouts[6])
    chart, *_ = _bar_chart(slide, [2021], [BarGroup("中央", True, [1.0], None)], box, "0", False)
    space = chart._chartSpace
    assert space.find(qn("c:roundedCorners")).get("val") == "0"
    ln = space.find(f"{qn('c:spPr')}/{qn('a:ln')}")
    assert ln.find(f"{qn('a:solidFill')}/{qn('a:srgbClr')}").get("val") == "BFBFBF"
    # 元素順序要符合 schema，PowerPoint 才開得起來
    order = [el.tag.split("}")[1] for el in space]
    assert order.index("roundedCorners") < order.index("chart") < order.index("spPr") < order.index("txPr")
    item = next(i for i in deck_preview(prs)[0].items if i["kind"] == "chart")
    assert "solid #BFBFBF" in item["style"]


def test_few_groups_keep_normal_bar_width():
    from app.reports.pptx_report import MIN_CHART_SHARE
    from app.reports.trends import BAR_MIN_SLOTS, bar_span
    assert bar_span(BAR_MIN_SLOTS) == (0, 1) and bar_span(9) == (0, 1)
    offset, share = bar_span(1)
    assert share == 1 / BAR_MIN_SLOTS and abs(offset * 2 + share - 1) < 1e-9      # 置中
    box = DEFAULT_LAYOUT["trend_bar"]["chart"]
    prs = Presentation()
    slide = prs.slides.add_slide(prs.slide_layouts[6])
    one = [BarGroup("國立中央大學", True, [6, 5, 3, 2, 5], None)]
    _, top, area, frame = _bar_chart(slide, [2021, 2022, 2023, 2024, 2025], one, box, "0", False)
    assert frame.w == int(box.w * MIN_CHART_SHARE) and abs(frame.x + frame.w / 2 - (box.x + box.w / 2)) <= 1   # 圖框縮窄置中
    plot_w = frame.w * area[2]
    assert abs(plot_w - box.w * BAR_PLOT[2] / BAR_MIN_SLOTS) < 2                  # 柱子跟七組時一樣粗
    assert abs(area[0] + area[2] / 2 - 0.5) < 0.05                                 # 繪圖區大致置中
    assert _own_frame(slide, one, box, top, False, 11, area=area) is None          # 只有本系所不圈


def test_web_bar_svg_single_unit():
    from decimal import Decimal as D

    from app.reports.trends import Series, TrendChart
    from app.web.trend_svg import bar_svg
    chart = TrendChart("total", "college", "x", [2021, 2022, 2023, 2024, 2025],
                       [Series(1, "國立中央大學", True, {y: D(v) for y, v in zip(range(2021, 2026), "65325")})])
    svg = str(bar_svg(chart))
    assert 'stroke="#ff0000"' not in svg
    widths = [float(w) for w in __import__("re").findall(r'<rect x="[\d.]+" y="[\d.]+" width="([\d.]+)" height', svg)]
    assert widths and max(widths) < 30


def test_axis_leaves_room_when_bars_hit_top():
    assert _nice_axis(1, 0) == (2, 1)                 # 篇數全是 1：不要讓柱子頂到上緣
    assert _nice_axis(50, 0) == (55, 5)
    assert _nice_axis(0, 0) == (1, 1)                 # 沒有資料不加
    assert _nice_axis(1.87, 2) == (2.0, 0.2)          # 有空間時不加


def test_long_labels_stay_horizontal_and_wrap():
    """工學院系所名很長：標籤固定水平（不斜排、不截成「材料科學…」），繪圖區往上縮給折行，紅框包住兩行標籤。"""
    from app.reports.pptx_report import _label_lines
    box = DEFAULT_LAYOUT["trend_bar"]["chart"]
    names = ["材料科學與工程學系", "化學工程與材料工程學系", "土木工程學系", "機械工程學系", "環境工程研究所",
             "能源工程研究所", "光機電工程研究所", "營建管理研究所", "太空科學與工程學系"]
    groups = [BarGroup(n, i == 1, [1, 0, 1, 1, 0], None) for i, n in enumerate(names)]
    prs = Presentation()
    slide = prs.slides.add_slide(prs.slide_layouts[6])
    chart, top, area, frame_box = _bar_chart(slide, [2021, 2022, 2023, 2024, 2025], groups, box, "0", False)
    body = chart.category_axis._element.find(qn("c:txPr")).find(qn("a:bodyPr"))
    assert body.get("rot") == "0"
    lines = _label_lines(groups, frame_box, area, 11)
    assert lines >= 2 and area[3] < BAR_PLOT[3]
    assert top == 2
    frame = _own_frame(slide, groups, frame_box, top, False, 11, area=area)
    plot_bottom = frame_box.y + frame_box.h * (area[1] + area[3])
    assert frame.top + frame.height >= plot_bottom + 11 * 12700 * 1.25 * lines


def test_long_labels_prewrapped_and_never_skipped():
    """PowerPoint 放不下標籤時會隔一個才顯示一個（不會自動折行）：標籤先換好行，並強制每個都顯示。"""
    from app.reports.pptx_report import _wrap_label
    assert _wrap_label("土木工程學系", 8) == "土木工程學系"
    assert _wrap_label("材料科學與工程研究所", 6) == "材料科學與\n工程研究所"       # 平均分行，不剩一個字
    assert _wrap_label("化學工程與材料工程學系", 4) == "化學工程\n與材料工\n程學系"   # 最多三行
    box = DEFAULT_LAYOUT["trend_bar"]["chart"]
    names = ["環境工程研究所", "化學工程與材料工程學系", "材料科學與工程研究所", "機械工程學系", "土木工程學系",
             "光機電工程研究所"]
    groups = [BarGroup(n, i == 1, [90, 92, 96, 99, 119], None) for i, n in enumerate(names)]
    prs = Presentation()
    slide = prs.slides.add_slide(prs.slide_layouts[6])
    chart, *_ = _bar_chart(slide, [2021, 2022, 2023, 2024, 2025], groups, box, "0", False, 16)
    cats = list(chart.plots[0].categories)
    assert any("\n" in c for c in cats) and [c.replace("\n", "") for c in cats] == names
    ax = chart.category_axis._element
    assert ax.find(qn("c:tickLblSkip")).get("val") == "1"
    order = [el.tag.split("}")[1] for el in ax]
    assert order.index("tickLblSkip") > order.index("lblOffset")      # 依 schema 順序，PowerPoint 才打得開
