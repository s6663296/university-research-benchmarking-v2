"""每次分析一份 Excel：所有表格各一張工作表，附查詢條件、逐篇指標、教師數、待確認、版本備註（設計 §9.3）。

數字格附儲存格註解說明計算方式與來源（2026-10-31-cell-provenance §6）。
"""

import json
import re
from decimal import Decimal
from pathlib import Path

from openpyxl import Workbook
from openpyxl.comments import Comment
from openpyxl.utils import get_column_letter
from openpyxl.styles import Font
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db.models import Anomaly, Run, RunPublication, RunUnit, Unit
from app.funding.service import funding_notes, funding_table, run_colleges
from app.metrics.indicators import INDICATORS
from app.reports.provenance import Explainer, Explanation
from app.reports.tables import SUMMARY_INDICATORS, indicator_table, run_groups, summary_table
from app.reports.trends import RECENT_NOTE, TREND_INDICATORS, trend_chart, trend_label
from app.runs.anomaly import KIND_LABELS
from app.runs.executor import pub_fields
from app.runs.scope import COMPARISON_LABELS
from app.teachers.moe import TEACHER_COLUMNS

RED = Font(color="FFFF0000")
BOLD = Font(bold=True)
PENDING = "待確認"


def sheet_title(text: str) -> str:
    return re.sub(r"[\[\]:*?/\\]", "", text)[:31]


def _num(value: Decimal | None):
    return PENDING if value is None else float(value)


def _append(ws, values, font=None, number_cols=()):
    ws.append(list(values))
    row = ws._current_row  # 剛加的這一列；ws.max_row 每次都掃過全部儲存格，逐篇工作表有上萬列時很慢
    for c in number_cols:
        cell = ws.cell(row, c)
        if isinstance(cell.value, float):
            cell.number_format = "0.00"
    if font is not None:
        for cell in ws[row]:
            cell.font = font


def _comment(ws, col: int, e: Explanation | None) -> None:
    """在最後一列的第 col 欄加上來源說明註解。"""
    if e is None:
        return
    text = e.plain_text()
    lines = sum(1 + len(line) // 40 for line in text.splitlines())
    ws.cell(ws._current_row, col).comment = Comment(text, "系統", width=420, height=min(22 * lines + 20, 400))


def _indicator_sheet(wb, session, run, ind, groups, explainer):
    ws = wb.create_sheet(sheet_title(ind.label))
    for g in groups:
        title = {"benchmark": f"對標學校比較：{g.key}", "college": f"{g.key}內系所比較",
                 "custom": "自訂比較"}[g.comparison]
        t = indicator_table(session, run.id, g.comparison, g.key, ind.id, explainer=explainer)
        _append(ws, [f"{title}（{t.ranking_coverage}）" if t.ranking_coverage else title], BOLD)
        if ind.aggregate == "count":
            n = run.period_to - run.period_from + 1
            rate = "師均 (A/B)（篇／人年）" if run.uses_teacher_years else "師均 (A/B)"
            _append(ws, ["單位", f"{n}年篇數 (A)", f"{run.publication_teacher_label} (B)", rate, "名次", "教師數人工修改"], BOLD)
            for r in t.rows:
                _append(ws, [r.label, PENDING if r.raw is None else int(r.raw),
                             PENDING if r.teachers is None else r.teachers, _num(r.value), r.rank,
                             "是" if r.teacher_manual else ""],
                        RED if r.is_ncu else None, number_cols=(4,))
                for col, key in enumerate(("raw", "teachers", "value", "rank"), start=2):
                    _comment(ws, col, r.explain.get(key))
        else:
            _append(ws, ["單位", ind.label, "名次"], BOLD)
            for r in t.rows:
                _append(ws, [r.label, _num(r.value), r.rank], RED if r.is_ncu else None, number_cols=(2,))
                _comment(ws, 2, r.explain.get("value"))
                _comment(ws, 3, r.explain.get("rank"))
        ws.append([])


def _trend_sheet(wb, session: Session, run: Run, groups, explainer) -> None:
    """逐年趨勢：各比較群組、各指標一塊表（單位 × 年），與網頁、簡報的線圖同一份數字。"""
    ws = wb.create_sheet("逐年趨勢")
    ws.append(["依論文出版年分年，用逐篇指標計算；篇數類為逐年篇數（未除以教師數），FWCI 為該年有值論文的平均。"
               "可用「逐篇指標」工作表篩選 year 欄核對。"])
    ws.append([f"註：{RECENT_NOTE}"])
    ws.append([])
    for g in groups:
        title = {"benchmark": f"對標學校比較：{g.key}", "college": f"{g.key}內系所比較",
                 "custom": "自訂比較"}[g.comparison]
        for ind_id in TREND_INDICATORS:
            chart = trend_chart(session, run.id, g.comparison, g.key, ind_id, explainer)
            _append(ws, [f"{title}｜{trend_label(chart.indicator)}"], BOLD)
            _append(ws, ["單位", *chart.years], BOLD)
            for s in chart.series:
                values = [PENDING if v is None else (float(v) if chart.indicator.aggregate == "mean" else int(v))
                          for v in s.values.values()]
                _append(ws, [s.label, *values], RED if s.is_ncu else None,
                        number_cols=range(2, 2 + len(chart.years)))
            ws.append([])


def _funding_sheets(wb, session: Session, run: Run) -> None:
    """計畫經費（經分表）：各系所年平均，以及計入的每一筆計畫（附經分表列號，方便與人工計算核對）。"""
    tables = [t for t in (funding_table(session, run, c) for c in run_colleges(session, run)) if t.has_data]
    if not tables:
        return
    ws = wb.create_sheet("計畫經費")
    detail = wb.create_sheet("計畫經費明細")
    _append(detail, ["學院", "中大系所", "年度", "計畫主類", "計畫類別", "計畫流水號", "國科會計畫編號", "計畫名稱",
                     "計畫主持人", "主聘單位一級", "主聘單位二級", "執行單位二級", "委託單位", "經費總額", "經分表列號"], BOLD)
    for t in tables:
        _append(ws, [f"{t.college}國科會及產學計畫經費年平均（{'、'.join(map(str, t.years))} 年度）"], BOLD)
        n = len(t.years)
        ws.append([f"計算：A = 國科會經費合計 ÷ {n}（年度數）；B = 產學經費合計 ÷ {n}；C = A + B；"
                   f"D = {t.teacher_label}（{t.teacher_period} 學年度）；師均經費 = {t.per_faculty_formula}"])
        _append(ws, ["系所", "國科會件數", "國科會件數年平均", "國科會經費合計", "國科會年平均 (A)", "產學件數",
                     "產學經費合計", "產學年平均 (B)", "加總 (C=A+B)", f"{t.teacher_label} (D)", f"師均經費 ({t.per_faculty_header})", "年度數"], BOLD)
        for r in t.rows:
            ws.append([r.ncu_dept, r.nstc_count, float(r.nstc_count_avg), float(r.nstc_amount), float(r.nstc_avg),
                       r.industry_count, float(r.industry_amount), float(r.industry_avg), float(r.total_avg),
                       PENDING if r.teachers is None else r.teachers,
                       PENDING if r.per_faculty is None else float(r.per_faculty), len(t.years)])
            for c in (4, 5, 7, 8, 9, 11):
                ws.cell(ws.max_row, c).number_format = "#,##0"
            ws.cell(ws.max_row, 3).number_format = "0.00"
            for p in r.projects:
                detail.append([t.college, r.ncu_dept, p.year, p.main_category, p.category, p.serial, p.nstc_no,
                               p.title, p.pi, p.pi_college, p.pi_dept, p.exec_dept, p.sponsor, float(p.amount), p.row])
                detail.cell(detail.max_row, 14).number_format = "#,##0"
        for line in funding_notes(t):
            ws.append([line])
        ws.append([])


def build_run_workbook(session: Session, run_id: int, out_path: Path) -> Path:
    run = session.get(Run, run_id)
    groups = run_groups(session, run)
    notes = json.loads(run.notes_json or "{}")
    explainer = Explainer(session, run_id)
    wb = Workbook()

    ws = wb.active
    ws.title = "排名總表"
    colleges = list(dict.fromkeys(g.key for g in groups if g.comparison == "college"))
    labels = {i.id: i.label for i in INDICATORS}
    for college in colleges:
        _append(ws, [f"{college}各系所論文指標排名"], BOLD)
        _append(ws, ["單位", "對外/對內項目", *(labels[i] for i in SUMMARY_INDICATORS)], BOLD)
        for s in summary_table(session, run_id, college, explainer):
            item = f"對標學校: {s.group_size}間" if s.comparison == "benchmark" else f"{college}內"
            ws.append([s.dept_label, item, *(s.rank_label(i) for i in SUMMARY_INDICATORS)])
            for col, ind_id in enumerate(SUMMARY_INDICATORS, start=3):
                _comment(ws, col, s.explain.get(ind_id))
        ws.append([])

    _funding_sheets(wb, session, run)

    for ind in INDICATORS:
        _indicator_sheet(wb, session, run, ind, groups, explainer)
    _trend_sheet(wb, session, run, groups, explainer)

    run_units = list(session.scalars(select(RunUnit).where(RunUnit.run_id == run_id).order_by(RunUnit.id)))
    units = {ru.unit_id: session.get(Unit, ru.unit_id) for ru in run_units}

    ws = wb.create_sheet("查詢條件")
    _append(ws, ["學校", "中大系所", "該校系所", "角色", "Scopus 查詢字串", "狀態", "篇數", "取得時間", "錯誤"], BOLD)
    for ru in run_units:
        u = units[ru.unit_id]
        ws.append([u.school, u.ncu_dept, u.dept_zh, ru.role, ru.query, ru.status, ru.eid_count,
                   ru.fetched_at.strftime("%Y-%m-%d %H:%M") if ru.fetched_at else "", ru.error or ""])

    ws = wb.create_sheet("逐篇指標")
    fields = ["year", "q1", "top1", "top10", "fwci", "intl_collab", "citations", "in_scival"]
    ws.append(["核對方式：用標題列的篩選選出學校、中大系所，再篩指標欄（q1、top1、top10、intl_collab）= TRUE，"
               "筆數即為該指標的篇數 A；fwci、citations 欄可直接加總。"])
    _append(ws, ["學校", "中大系所", "該校系所", "scopus_id", "eid", *fields], BOLD)
    for p in session.execute(select(RunPublication.unit_id, RunPublication.scopus_id, RunPublication.eid,
                                    RunPublication.metrics_json).where(RunPublication.run_id == run_id)
                             .order_by(RunPublication.unit_id, RunPublication.id)):
        u = units[p.unit_id]
        d = pub_fields(p.metrics_json)
        ws.append([u.school, u.ncu_dept, u.dept_zh, p.scopus_id, p.eid,
                   *(float(d["fwci"]) if f == "fwci" and d.get("fwci") is not None else d.get(f) for f in fields)])
    ws.auto_filter.ref = f"A2:{get_column_letter(5 + len(fields))}{max(ws.max_row, 2)}"
    ws.freeze_panes = "A3"

    ws = wb.create_sheet("教師數")
    _append(ws, ["學校", "中大系所", "該校系所", "教師數", "來源", "原因",
                 "教育部學年", "欄位", "系所代碼", "系所名稱", "該列人數"], BOLD)
    for ru in run_units:
        u = units[ru.unit_id]
        details = ru.publication_teacher_details
        if not details and ru.teacher_detail_json:
            details = [dict(json.loads(ru.teacher_detail_json), count=ru.teacher_count)]
        if not details:  # 舊分析沒有快照
            source, _, reason = ru.teacher_source.partition(":")
            base = [u.school, u.ncu_dept, u.dept_zh, PENDING if ru.teacher_count is None else ru.teacher_count,
                    {"moe": "教育部", "missing": "缺資料", "manual": "人工修改"}.get(source, source), reason]
            ws.append([*base, "", "", "未保存", "", ""])
            continue
        for detail in details:
            source = detail["source"]
            base = [u.school, u.ncu_dept, u.dept_zh, PENDING if detail["count"] is None else detail["count"],
                    {"moe": "教育部", "missing": "缺資料", "manual": "人工修改"}.get(source, source),
                    (detail.get("override") or {}).get("reason", "")]
            moe = [detail["academic_year"], TEACHER_COLUMNS.get(detail["column"], detail["column"])]
            for r in detail["rows"] or [dict(code="查無對應", name="", value=None)]:
                ws.append([*base, *moe, r["code"], r["name"], r["value"]])

    ws = wb.create_sheet("待確認")
    _append(ws, ["類型", "學校", "中大系所", "說明", "狀態", "備註"], BOLD)
    for a in session.scalars(select(Anomaly).where(Anomaly.run_id == run_id).order_by(Anomaly.id)):
        u = units.get(a.unit_id)
        ws.append([KIND_LABELS.get(a.kind, a.kind), u.school if u else "", u.ncu_dept if u else "", a.detail,
                   "已確認" if a.status == "confirmed" else "待確認", a.resolution_note or ""])

    ws = wb.create_sheet("版本備註")
    rows = [
        ("分析編號", run.id), ("建立時間", run.created_at.strftime("%Y-%m-%d %H:%M")),
        ("期間", f"{run.period_from}-{run.period_to}"),
        ("比較範圍", "、".join(COMPARISON_LABELS[c] for c in sorted({g.comparison for g in groups}))),
        ("資料取得日期", notes.get("data_date", "")), ("資料來源", notes.get("source", "")),
        ("教師數", f"教育部公開資訊平台 {run.publication_teacher_period} 學年度"),
        ("排除自我引用", notes.get("self_citation", "")),
        *((f"指標重要性：{i.label}", (notes.get("importance") or {}).get(i.id, "")) for i in INDICATORS),
        ("補充說明", notes.get("extra", "")),
    ]
    for row in rows:
        ws.append(list(row))

    out_path.parent.mkdir(parents=True, exist_ok=True)
    wb.save(out_path)
    return out_path
