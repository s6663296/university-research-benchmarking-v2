from decimal import Decimal

import pytest
from openpyxl import load_workbook
from pptx import Presentation

from app.funding.parser import FundingFormatError, parse_funding
from app.funding.service import count_text, funding_table, import_funding, money
from app.reports.pptx_report import build_dept_report
from app.reports.xlsx_report import build_run_workbook
from tests.funding_builder import build_funding, sample_funding


def test_parse_reads_header_row_and_generated_time():
    parsed = parse_funding(sample_funding())
    assert parsed.generated_at == "2026-11-02 09:57:42"
    assert parsed.years == [114]
    first = parsed.projects[0]
    assert (first.row, first.main_category, first.pi_dept, first.amount) == (3, "國科會計畫", "資訊管理學系", 1000000)


def test_parse_rejects_other_files():
    from tests.moe_builder import sample_moe
    with pytest.raises(FundingFormatError):
        parse_funding(sample_moe())


def test_parse_skips_rows_without_year():
    parsed = parse_funding(build_funding([(None, "國科會計畫", "管理學院", "資訊管理學系", 1),
                                          (114, "國科會計畫", "管理學院", "資訊管理學系", 2)]))
    assert len(parsed.projects) == 1 and "第 3 列" in parsed.warnings[0]


def test_import_is_idempotent(session):
    data = sample_funding()   # 同一份檔案（每次產生的 xlsx 內含存檔時間，內容會不同）
    a, _ = import_funding(session, "f.xlsx", data)
    b, _ = import_funding(session, "f2.xlsx", data)
    assert a.id == b.id and a.row_count == 6


async def test_funding_table_single_year(session, done_run):
    import_funding(session, "f.xlsx", sample_funding())
    t = funding_table(session, done_run, "管理學院")
    assert t.years == [114] and t.missing_years == [110, 111, 112, 113]
    rows = {r.ncu_dept: r for r in t.rows}
    im = rows["資訊管理學系"]
    assert (im.nstc_count, im.nstc_amount, im.industry_amount) == (2, 1500000, 300000)  # 技術服務收入不計入
    assert im.total_avg == 1800000 and im.per_faculty == Decimal(1800000) / im.teachers
    assert rows["財務金融學系"].nstc_amount == 800000
    assert rows["會計研究所"].nstc_amount == 0
    assert t.rows[0].ncu_dept == "資訊管理學系"  # 依國科會年平均排序


async def test_average_over_years_and_newer_file_wins(session, done_run):
    import_funding(session, "113.xlsx", build_funding([(113, "國科會計畫", "管理學院", "資訊管理學系", 400000)]))
    import_funding(session, "114舊.xlsx", build_funding([(114, "國科會計畫", "管理學院", "資訊管理學系", 1)]))
    import_funding(session, "114新.xlsx", build_funding([(114, "國科會計畫", "管理學院", "資訊管理學系", 600000),
                                                        (114, "國科會計畫", "管理學院", "資訊管理學系", 200000)]))
    t = funding_table(session, done_run, "管理學院")
    im = next(r for r in t.rows if r.ncu_dept == "資訊管理學系")
    assert t.years == [113, 114] and t.sources[114].filename == "114新.xlsx"
    assert im.nstc_avg == 600000 and count_text(im.nstc_count_avg) == "1.50"


def _run_unit(session, run, dept):
    from sqlalchemy import select
    from app.db.models import RunUnit, Unit
    return session.scalars(select(RunUnit).join(Unit, Unit.id == RunUnit.unit_id).where(
        RunUnit.run_id == run.id, Unit.ncu_dept == dept, RunUnit.role == "ncu")).first()


async def test_per_faculty_uses_teacher_years_of_funding_years(session, done_run):
    """與論文師均一致：經費總額 ÷ 經費年度（民國年 = 學年度）的教師人年。"""
    import_funding(session, "113.xlsx", build_funding([(113, "國科會計畫", "管理學院", "資訊管理學系", 400000)]))
    import_funding(session, "114.xlsx", build_funding([(114, "產學合作計畫", "管理學院", "資訊管理學系", 800000)]))
    t = funding_table(session, done_run, "管理學院")
    im = next(r for r in t.rows if r.ncu_dept == "資訊管理學系")
    saved = {d["academic_year"]: d["count"] for d in _run_unit(session, done_run, "資訊管理學系").publication_teacher_details}
    assert im.teachers == saved[113] + saved[114]
    assert im.per_faculty == Decimal(1200000) / im.teachers == im.total_avg / (Decimal(im.teachers) / 2)
    assert (t.teacher_label, t.teacher_period, t.per_faculty_header) == ("教師人年", "113、114", "C×2/D")


async def test_per_faculty_pending_when_a_funding_year_lacks_teachers(session, done_run):
    from tests.run_helpers import remove_publication_teacher_year
    remove_publication_teacher_year(_run_unit(session, done_run, "資訊管理學系"), 113)
    session.commit()
    import_funding(session, "113.xlsx", build_funding([(113, "國科會計畫", "管理學院", "資訊管理學系", 400000)]))
    im = next(r for r in funding_table(session, done_run, "管理學院").rows if r.ncu_dept == "資訊管理學系")
    assert im.teachers is None and im.per_faculty is None


async def test_unit_outside_run_looks_up_each_funding_year(session, done_run):
    from app.db.models import Unit
    from app.teachers.service import teacher_counts, teacher_key
    session.delete(_run_unit(session, done_run, "會計研究所"))
    session.commit()
    import_funding(session, "f.xlsx", build_funding([(113, "國科會計畫", "管理學院", "會計研究所", 1),
                                                    (114, "國科會計畫", "管理學院", "會計研究所", 1)]))
    row = next(r for r in funding_table(session, done_run, "管理學院").rows if r.ncu_dept == "會計研究所")
    unit = session.get(Unit, row.unit_id)
    expected = sum(next(iter(teacher_counts(session, done_run.teacher_import_id, y, "total",
                                            [teacher_key(unit)]).values())).value for y in (113, 114))
    assert row.teachers == expected


async def test_legacy_run_keeps_single_year_teachers(session, done_run):
    import json
    scope = json.loads(done_run.scope_json)
    scope.pop("publication_teacher_years")
    done_run.scope_json = json.dumps(scope)
    session.commit()
    import_funding(session, "113.xlsx", build_funding([(113, "國科會計畫", "管理學院", "資訊管理學系", 400000)]))
    import_funding(session, "114.xlsx", build_funding([(114, "國科會計畫", "管理學院", "資訊管理學系", 800000)]))
    t = funding_table(session, done_run, "管理學院")
    im = next(r for r in t.rows if r.ncu_dept == "資訊管理學系")
    assert im.teachers == _run_unit(session, done_run, "資訊管理學系").teacher_count
    assert im.per_faculty == Decimal(600000) / im.teachers
    assert (t.teacher_label, t.teacher_period, t.per_faculty_header) == ("單年教師數", "114", "C/D")


async def test_funding_cell_explains_teacher_years_and_per_faculty(session, done_run):
    from app.reports.provenance import funding_cell
    import_funding(session, "113.xlsx", build_funding([(113, "國科會計畫", "管理學院", "資訊管理學系", 400000)]))
    import_funding(session, "114.xlsx", build_funding([(114, "產學合作計畫", "管理學院", "資訊管理學系", 800000)]))
    t = funding_table(session, done_run, "管理學院")
    im = next(r for r in t.rows if r.ncu_dept == "資訊管理學系")
    saved = {d["academic_year"]: d["count"] for d in _run_unit(session, done_run, "資訊管理學系").publication_teacher_details}
    d = funding_cell(t, im, "teachers")
    assert d.substituted == f"{saved[113]} + {saved[114]} = {im.teachers} 人年"
    assert [s.label for s in d.sources] == ["113 學年度", "114 學年度"] and "教育部 113 學年" in d.sources[0].text
    pf = funding_cell(t, im, "per_faculty")
    assert pf.formula == t.per_faculty_formula and pf.missing_reason is None
    assert pf.substituted == f"1,200,000 ÷ {im.teachers} = {money(im.per_faculty)}"
    assert {s.label for s in pf.sources} >= {"經費", "D", "經分表"}
    assert "國科會 1 件 400,000" in pf.sources[0].text and "產學 1 件 800,000" in pf.sources[0].text


async def test_funding_cell_pending_names_missing_year(session, done_run):
    from app.reports.provenance import funding_cell
    from tests.run_helpers import remove_publication_teacher_year
    remove_publication_teacher_year(_run_unit(session, done_run, "資訊管理學系"), 113)
    session.commit()
    import_funding(session, "113.xlsx", build_funding([(113, "國科會計畫", "管理學院", "資訊管理學系", 400000)]))
    t = funding_table(session, done_run, "管理學院")
    im = next(r for r in t.rows if r.ncu_dept == "資訊管理學系")
    for column in ("teachers", "per_faculty"):
        e = funding_cell(t, im, column)
        assert "113 學年度" in e.missing_reason and e.substituted is None


async def test_funding_cell_legacy_run_single_year(session, done_run):
    import json
    from app.reports.provenance import funding_cell
    scope = json.loads(done_run.scope_json)
    scope.pop("publication_teacher_years")
    done_run.scope_json = json.dumps(scope)
    session.commit()
    import_funding(session, "f.xlsx", sample_funding())
    t = funding_table(session, done_run, "管理學院")
    im = next(r for r in t.rows if r.ncu_dept == "資訊管理學系")
    assert funding_cell(t, im, "teachers").substituted == f"{im.teachers} 位"
    assert funding_cell(t, im, "per_faculty").substituted == f"1,800,000 ÷ {im.teachers} = {money(im.per_faculty)}"


async def test_years_outside_period_are_ignored(session, done_run):
    import_funding(session, "f.xlsx", build_funding([(109, "國科會計畫", "管理學院", "資訊管理學系", 5)]))
    assert not funding_table(session, done_run, "管理學院").has_data


def test_money_format():
    assert money(Decimal("1883172.5")) == "1,883,173"
    assert money(Decimal(0)) == "-"
    assert money(None) == "待確認"


def _texts(slide):
    return "\n".join(s.text_frame.text for s in slide.shapes if s.has_text_frame)


async def test_pptx_has_funding_section_and_renumbers(session, done_run, tmp_path):
    import_funding(session, "f.xlsx", sample_funding())
    p = Presentation(build_dept_report(session, done_run.id, "資訊管理學系", tmp_path / "r.pptx"))
    toc = _texts(p.slides[1])
    assert "I. 管理學院國科會及產學計畫經費年平均" in toc and "II. 管理學院各系所論文指標於對標學校排名" in toc
    funding = _texts(p.slides[2])
    assert "I. 國科會及產學計畫經費" in funding                      # 章節標籤
    assert p.slides[2].shapes.title.text == "管理學院國科會及產學計畫經費年平均"
    table = next(s.table for s in p.slides[2].shapes if s.has_table)
    rows = [[c.text for c in r.cells] for r in table.rows]
    assert rows[0] == ["系所", "國科會\n件數", "國科會\n年平均 (A)", "產學\n年平均 (B)", "加總\n(C=A+B)", "教師人年\n(D)",
                       "師均經費\n(C/D)"]
    assert rows[1][:5] == ["資訊管理學系", "2", "1,500,000", "300,000", "1,800,000"]
    assert rows[3][3] == "-"                                       # 會計所沒有產學計畫
    assert table.cell(1, 0).text_frame.paragraphs[0].runs[0].font.color.rgb == (0xFF, 0, 0)   # 本系所標紅
    assert "缺少 110、111、112、113 年度" in _texts(p.slides[2])
    assert "II. 論文指標排名總覽" in _texts(p.slides[3])
    assert "III. 資訊管理學系各指標比較" in _texts(p.slides[4])
    assert p.slides[4].shapes.title.text == "2021-2025 論文發表篇數師均"


async def test_pptx_multi_year_funding_header_keeps_font_large(session, done_run, tmp_path):
    """多年度時表頭加上「(年平均)」：要獨立成一行，不然件數欄放不下，整張表會掉到最小字級。"""
    for year in (113, 114):
        import_funding(session, f"{year}.xlsx", build_funding([(year, "國科會計畫", "管理學院", "資訊管理學系", 12345678)]))
    p = Presentation(build_dept_report(session, done_run.id, "資訊管理學系", tmp_path / "r.pptx"))
    table = next(s.table for s in p.slides[2].shapes if s.has_table)
    assert table.cell(0, 1).text == "國科會\n件數\n(年平均)"
    assert table.cell(1, 2).text_frame.paragraphs[0].runs[0].font.size.pt >= 16


async def test_pptx_without_funding_is_unchanged(session, done_run, tmp_path):
    p = Presentation(build_dept_report(session, done_run.id, "資訊管理學系", tmp_path / "r.pptx"))
    assert "I. 管理學院各系所論文指標於對標學校排名" in _texts(p.slides[1])
    assert "I. 論文指標排名總覽" in _texts(p.slides[2])
    assert "II. 資訊管理學系各指標比較" in _texts(p.slides[3])


async def test_xlsx_funding_sheets(session, done_run, tmp_path):
    import_funding(session, "f.xlsx", sample_funding())
    wb = load_workbook(build_run_workbook(session, done_run.id, tmp_path / "r.xlsx"))
    assert "計畫經費" in wb.sheetnames and "計畫經費明細" in wb.sheetnames
    detail = list(wb["計畫經費明細"].iter_rows(min_row=2, values_only=True))
    assert len(detail) == 4 and {r[1] for r in detail} == {"資訊管理學系", "財務金融學系"}


def test_web_upload_list_and_delete(client):
    r = client.post("/funding/import", files={"file": ("經分表.xlsx", sample_funding())})
    assert r.status_code == 200 and "經分表.xlsx" in r.text and "資訊管理學系" in r.text and "1,500,000" in r.text
    assert "計畫經費統計表" in client.get("/").text            # 導覽列
    r = client.post("/funding/1/delete")
    assert "尚未匯入" in r.text


def test_web_upload_rejects_wrong_file(client):
    r = client.post("/funding/import", files={"file": ("x.xlsx", b"not an xlsx")})
    assert r.status_code == 400 and "無法讀取" in r.text


def test_funding_template_download(client):
    from io import BytesIO
    from openpyxl import load_workbook
    from app.funding.template import HEADERS
    r = client.get("/funding/template.xlsx")
    assert r.status_code == 200 and "attachment" in r.headers["content-disposition"]
    ws = load_workbook(BytesIO(r.content)).active
    assert [c.value for c in ws[2]] == list(HEADERS) and len(HEADERS) == 102
    assert ws.max_row == 3 and ws["A3"].value == "範例"             # 只有一列示範資料
    assert any(str(c.value).startswith("【範例資料】") for c in ws[3] if c.value)
    with pytest.raises(FundingFormatError, match="沒有任何計畫資料"):   # 欄位名稱列讀得到，示範列被略過
        parse_funding(r.content)
    assert "/funding/template.xlsx" in client.get("/funding").text


def test_funding_template_matches_parser_columns():
    from app.funding.parser import COLUMNS
    from app.funding.template import HEADERS
    assert set(COLUMNS.values()) <= set(HEADERS)


def test_run_detail_funding_tab(client, web_done_run):
    r = client.get(f"/runs/{web_done_run}?ind=funding")
    assert r.status_code == 200 and "?ind=funding" in r.text and "沒有經分表資料" in r.text
    client.post("/funding/import", files={"file": ("經分表.xlsx", sample_funding())})
    r = client.get(f"/runs/{web_done_run}?ind=funding")
    assert "加總 (C=A+B)" in r.text and "師均經費 (C/D)" in r.text
    assert "1,800,000" in r.text and "計入的計畫明細" in r.text
    assert r.text.count('class="ev-body"') >= 2 and "evidence?fund=per_faculty&amp;college=" in r.text and '<span class="ev-k">公式</span><span>C ÷ D</span>' in r.text



def test_funding_evidence_drawer(client, web_done_run):
    from urllib.parse import quote
    import re
    client.post("/funding/import", files={"file": ("經分表.xlsx", sample_funding())})
    page = client.get(f"/runs/{web_done_run}?ind=funding").text
    unit = re.search(r"evidence\?fund=per_faculty&amp;college=[^&]+&amp;unit=(\d+)", page).group(1)
    base = f"/runs/{web_done_run}/evidence?college={quote('管理學院')}&unit={unit}"
    r = client.get(base + "&fund=per_faculty")
    assert r.status_code == 200 and "計入的計畫（" in r.text and "教育部對應明細" in r.text and "經分表列號" in r.text
    r = client.get(base + "&fund=teachers")
    assert r.status_code == 200 and "教育部對應明細" in r.text and "計入的計畫（" not in r.text
    assert client.get(base + "&fund=bogus").status_code == 404
    assert client.get(f"/runs/{web_done_run}/evidence?fund=teachers&college=x&unit={unit}").status_code == 404


def test_funding_template_example_row_skipped_but_real_rows_imported():
    """直接在範本填資料、忘了刪示範列時，示範列不會被當成真的計畫。"""
    from io import BytesIO
    from openpyxl import load_workbook
    from app.funding.template import HEADERS, funding_template
    wb = load_workbook(BytesIO(funding_template()))
    ws = wb.active
    row = [None] * len(HEADERS)
    for name, value in {"計畫主類": "國科會計畫", "計畫主持人主聘單位二級": "財務金融學系", "年度": 114,
                        "經費總額": 500000}.items():
        row[HEADERS.index(name)] = value
    ws.append(row)
    buf = BytesIO()
    wb.save(buf)
    parsed = parse_funding(buf.getvalue())
    assert [(p.pi_dept, p.amount) for p in parsed.projects] == [("財務金融學系", 500000)]
