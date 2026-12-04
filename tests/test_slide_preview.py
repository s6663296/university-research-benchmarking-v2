from sqlalchemy import select

from app.db.models import Export
from app.db.settings_store import set_setting
from app.reports.pptx_report import ReportBuilder
from app.reports.slide_preview import deck_preview
from app.reports.trends import TREND_INDICATORS
from tests.test_pptx_report import tables_on


async def test_preview_has_every_slide_and_table_cell(session, done_run):
    prs = ReportBuilder(session, done_run.id, "資訊管理學系").compose()
    slides = deck_preview(prs)
    assert len(slides) == len(prs.slides)
    assert slides[0].background == "#1F3864"           # 封面深藍底
    for slide, page in zip(prs.slides, slides):
        tables = [item for item in page.items if item["kind"] == "table"]
        assert len(tables) == len(tables_on(slide))
        for table, item in zip(tables_on(slide), tables):
            shown = {"".join(r["text"] for p in cell["paras"] for r in p["runs"] if r)
                     for row in item["rows"] for cell in row["cells"]}
            assert {c.text.replace("\n", "") for row in table.rows for c in row.cells if not c.is_spanned} <= shown


async def test_preview_paragraph_font_matches_text(session, done_run):
    # 段落沒設字級時行高沿用網頁字級（15px），預覽縮小後表格每列被撐高、蓋到底部註腳
    slides = deck_preview(ReportBuilder(session, done_run.id, "資訊管理學系").compose())
    table = next(item for page in slides for item in page.items if item["kind"] == "table")
    para = table["rows"][1]["cells"][0]["paras"][0]
    assert para["style"].startswith("font-size:") and para["style"].split(";")[0] in para["runs"][0]["style"]


async def test_preview_draws_trend_lines(session, done_run):
    set_setting(session, "report_trends", True)
    slides = deck_preview(ReportBuilder(session, done_run.id, "資訊管理學系").compose())
    charts = [item for page in slides[9:] for item in page.items if item["kind"] == "chart"]
    assert len(charts) == 2 * len(TREND_INDICATORS)
    assert all(any(line["paths"] for line in c["lines"]) for c in charts)
    assert any(line["color"] == "#FF0000" for line in charts[0]["lines"])   # 本系所紅線


def test_preview_route_does_not_record_export(client, web_done_run):
    r = client.get(f"/runs/{web_done_run}/preview/dept/資訊管理學系")
    assert r.status_code == 200 and r.text.count('class="deck-slide"') >= 9 and "資訊管理學系" in r.text
    assert client.get(f"/runs/{web_done_run}/preview/dept/不存在").status_code == 404
    with client.app.state.session_factory() as s:
        assert s.scalars(select(Export).where(Export.run_id == web_done_run)).all() == []
    page = client.get(f"/runs/{web_done_run}?ind=downloads").text
    assert f'hx-get="/runs/{web_done_run}/preview/dept/' in page and 'id="deck-preview"' in page
