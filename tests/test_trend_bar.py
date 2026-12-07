"""逐年趨勢的直條圖樣式（研發處過往簡報「對標學校2021-2025 論文FWCI」）：組合圖、紅框、預覽、設定。"""

from pptx import Presentation
from pptx.chart.plot import BarPlot, LinePlot
from pptx.enum.shapes import MSO_SHAPE
from pptx.oxml.ns import qn

from app.db.settings_store import set_setting
from app.reports.pptx_report import (BAR_PLOT, OVERALL_NAME, RED, YEAR_COLORS, BarGroup, _bar_chart, _nice_axis,
                                     _own_frame, build_dept_report)
from app.reports.deck_layout import DEFAULT_LAYOUT
from app.reports.slide_preview import deck_preview
from app.reports.tables import indicator_table
from app.reports.trends import TREND_INDICATORS, trend_chart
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
    assert "III. 資訊管理學系逐年趨勢" in first and "對標學校2021-2025 論文總篇數" in first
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
    assert list(chart.plots[0].categories) == [s.label for s in expected.series]
    for i, year in enumerate(expected.years):
        assert list(chart.plots[0].series[i].values) == [float(s.values[year]) for s in expected.series]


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
    _, top = _bar_chart(slide, [2021, 2022], groups, box, "0.00", True)
    frame = _own_frame(slide, groups, box, top, True, 11)
    px, py, pw, ph = BAR_PLOT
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
