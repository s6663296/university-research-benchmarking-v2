import json
import logging
import zipfile
from collections.abc import Callable
from datetime import date
from pathlib import Path

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import FileResponse, RedirectResponse
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.ai.affiliations import classify as classify_affiliations
from app.ai.claude import ClaudeWriter
from app.ai.service import SummaryDraft, fresh_text
from app.db.models import Anomaly, Run, RunUnit, Unit
from app.db.settings_store import get_setting, set_setting
from app.elsevier import affiliation
from app.elsevier.client import ElsevierError, make_client
from app.elsevier.selfcite import get_strategy, usable_strategy_id
from app.funding.service import count_text, funding_notes, funding_table, money, run_colleges
from app.mapping.parser import is_ncu
from app.mapping.service import latest_version, units_of
from app.metrics.indicators import BY_ID, INDICATORS
from app.reports.exports import export_path, record_export
from app.reports.package import write_all_packages, write_dept_package
from app.reports.pptx_report import ReportBuilder, build_dept_report, report_filename
from app.reports.slide_preview import deck_preview
from app.reports.xlsx_report import build_run_workbook
from app.reports.provenance import Explainer, columns_of, evidence_papers, funding_cell
from app.reports.tables import SUMMARY_INDICATORS, fmt, indicator_table, summary_table
from app.reports.trends import CITATION_BASED, RECENT_NOTE, TREND_INDICATORS, fmt_trend, trend_chart, trend_label
from app.runs.anomaly import KIND_HINTS, KIND_LABELS, resolve_anomaly
from app.runs.executor import FETCHING
from app.runs.scope import COMPARISON_LABELS, RunConfig, default_period
from app.runs.service import create_run, mapping_schools, validate_run_period
from app.teachers.moe import import_years, latest_import
from app.web.deps import get_session, render
from app.web.live import watch_url
from app.web.trend_svg import bar_svg, trend_svg, web_colors

router = APIRouter()
log = logging.getLogger(__name__)

RUN_STATUS = {"pending": "等待中", "running": "執行中", "done": "完成", "failed": "失敗", "interrupted": "中斷",
              "stopped": "已停止"}
UNIT_STATUS = {"pending": "等待中", "scopus": "Scopus 查詢中", "scival": "SciVal 取指標中", "selfcite": "排除自我引用中", "done": "完成", "failed": "失敗"}


def _int(value, default: int) -> int:
    try:
        return int(str(value).strip())
    except (TypeError, ValueError):
        return default


def _latest_teacher_year(session: Session) -> int:
    imp = latest_import(session)
    years = import_years(imp) if imp else []
    return years[-1] if years else 0


def config_from_form(form, units: list[Unit], session: Session) -> RunConfig:
    ncu = [u for u in units if is_ncu(u.school)]
    colleges = set(form.getlist("colleges"))
    depts = dict.fromkeys([*form.getlist("ncu_depts"), *(u.ncu_dept for u in ncu if u.ncu_college in colleges)])
    y_from, y_to = default_period(date.today())
    ncu_depts = tuple(d for d in (u.ncu_dept for u in ncu) if d in depts)
    # 每個系所各自的對標學校（表單欄位 dept_school = "系所::學校"）；沒有這個欄位時沿用 schools 套用到全部系所
    schools = tuple(form.getlist("schools"))
    dept_schools: tuple = ()
    if "dept_school_form" in form:
        picked: dict[str, list[str]] = {d: [] for d in ncu_depts}
        for value in form.getlist("dept_school"):
            dept, _, school = str(value).partition("::")
            if dept in picked and school:
                picked[dept].append(school)
        dept_schools = tuple((d, tuple(v)) for d, v in picked.items())
        schools = tuple(dict.fromkeys(s for _, v in dept_schools for s in v))
    # 院內比較納入的系所（表單欄位 college_dept = "學院::系所"）；沒有這個欄位時納入整個學院
    college_depts: tuple = ()
    if "college_dept_form" in form:
        chosen: dict[str, list[str]] = {str(c): [] for c in form.getlist("college_dept_form")}
        for value in form.getlist("college_dept"):
            college, _, dept = str(value).partition("::")
            if college in chosen:
                chosen[college].append(dept)
        college_depts = tuple((c, tuple(v)) for c, v in chosen.items())
    return RunConfig(
        year_from=_int(form.get("year_from"), y_from), year_to=_int(form.get("year_to"), y_to),
        ncu_depts=ncu_depts,
        comparisons=frozenset(c for c in form.getlist("comparisons") if c in COMPARISON_LABELS),
        schools=schools,
        dept_schools=dept_schools, college_depts=college_depts,
        custom_unit_ids=tuple(_int(i, 0) for i in form.getlist("custom_unit_ids")),
        # 師均改用教師人年後不再讓使用者選單一學年度；保留最新學年度供舊欄位與期間比較使用
        academic_year=_int(form.get("academic_year"), _latest_teacher_year(session)),
        teacher_column=get_setting(session, "teacher_column"),
        force_refresh=bool(form.get("force_refresh")),
        allow_missing_teacher_years=form.get("allow_missing_teacher_years") == "1",
    )


def _form_page(request: Request, session: Session, cfg: RunConfig | None = None, error: str | None = None,
               status_code: int = 200):
    version, imp = latest_version(session), latest_import(session)
    units = units_of(session, version.id) if version else []
    ncu = [u for u in units if is_ncu(u.school)]
    colleges: dict[str, list[str]] = {}
    for u in ncu:
        colleges.setdefault(u.ncu_college or "（未分學院）", []).append(u.ncu_dept)
    schools = list(dict.fromkeys(u.school for u in units if not is_ncu(u.school)))
    # 對標學校表格：每個中大系所在各校對應的系所（mapping 上該校填 x 或空白就沒有）
    counterparts: dict[str, dict[str, Unit]] = {u.ncu_dept: {} for u in ncu}
    for u in units:
        if not is_ncu(u.school) and u.ncu_dept in counterparts:
            counterparts[u.ncu_dept].setdefault(u.school, u)
    unit_groups: dict[str, list[Unit]] = {}   # 自訂比較的單位清單：依學校分組，中大排最前
    for u in sorted(units, key=lambda u: not is_ncu(u.school)):
        unit_groups.setdefault(u.school, []).append(u)
    years = import_years(imp) if imp else []
    if cfg is None:
        y_from, y_to = default_period(date.today())
        cfg = RunConfig(y_from, y_to, (), frozenset({"benchmark", "college"}), tuple(schools), (),
                        years[-1] if years else 0, get_setting(session, "teacher_column"))
    return render(request, "run_new.html", status_code=status_code, cfg=cfg, colleges=colleges, schools=schools,
                  units=units, unit_groups=unit_groups, counterparts=counterparts, years=years, labels=COMPARISON_LABELS, error=error,
                  year_min=date.today().year - 10, year_max=date.today().year - 1,  # SciVal 只提供近 10 年、到去年為止
                  ready=version is not None)


@router.get("/runs/new")
def new_run(request: Request, session: Session = Depends(get_session)):
    """分析設定每次都從預設開始重選，不帶入上一次的選擇。"""
    return _form_page(request, session)


@router.post("/runs")
async def start_run(request: Request, session: Session = Depends(get_session)):
    form = await request.form()
    version = latest_version(session)
    cfg = config_from_form(form, units_of(session, version.id) if version else [], session)
    return await _launch(request, session, cfg)


@router.post("/runs/start")
def start_from_home(request: Request):
    """首頁「開始分析」：不沿用上一次設定，一律先到分析設定重選。"""
    if request.app.state.run_manager.any_full_running():  # 已有分析在背景執行，不重複開始（重新抓取單位不算）
        return RedirectResponse("/", status_code=303)
    return RedirectResponse("/runs/new", status_code=303)


def _classifier(request: Request, session: Session) -> affiliation.Classifier | None:
    """有設定 Claude Key 時，由 Claude 判斷規則分不出來的機構；沒有時只用規則。"""
    key = request.app.state.settings.anthropic_api_key
    if not key:
        return None
    writer = ClaudeWriter(key, get_setting(session, "ai_model"), effort="low")
    return lambda school, cands: classify_affiliations(writer, school, cands)


async def _launch(request: Request, session: Session, cfg: RunConfig):
    """確認 API 可用後建立分析並在背景執行，成功就回首頁看儀表板；失敗則回分析設定頁顯示原因。"""
    if latest_version(session) is None:
        return _form_page(request, session, cfg, "尚未匯入：對標學校資料表", 400)
    try:
        validate_run_period(cfg, latest_import(session))
    except ValueError as e:
        return _form_page(request, session, cfg, str(e), 400)
    settings = request.app.state.settings
    if not settings.elsevier_api_key:
        return _form_page(request, session, cfg, "尚未設定 API Key，請到「設定」頁填寫", 400)
    client = make_client(settings, session)
    strategy = get_strategy(usable_strategy_id(get_setting(session, "self_citation_strategy")))
    try:   # 選了 Citation Overview 時，先確認至少一組 Key 開通，不要分析到一半才失敗
        status = await client.check_connection(citation_overview=strategy.citation_overview)
        if status.ok:   # 各校的 Scopus 機構代碼與名稱相近的他機構（台科大、台大醫院）；已查過的不重查
            await affiliation.resolve(session, client, mapping_schools(session), _classifier(request, session))
    except ElsevierError as e:
        return _form_page(request, session, cfg, f"無法查詢學校的 Scopus 機構代碼：{e}", 400)
    finally:
        await client.aclose()
    if not status.ok:
        return _form_page(request, session, cfg, f"無法開始分析：{status.message}", 400)
    try:
        run = create_run(session, cfg)
    except ValueError as e:
        return _form_page(request, session, cfg, str(e), 400)
    request.app.state.run_manager.start(run.id)
    return RedirectResponse("/", status_code=303)


def refetch_state(request: Request, session: Session, run_id: int, unit_id: int,
                  kind: str | None = None) -> str | None:
    """「重新抓取」按鈕的狀態：queued／active（背景處理中）、done／failed（這一批已處理），None 表示可以按。

    kind：待確認頁的按鈕帶著問題類型，抓完後改說 unchanged（同一問題還在）或 resolved（問題消失）。"""
    refetch = request.app.state.run_manager.refetching(run_id)
    state = refetch.state(unit_id) if refetch is not None else None
    if state != "finished":
        return state
    ru = session.scalars(select(RunUnit).where(RunUnit.run_id == run_id, RunUnit.unit_id == unit_id)).first()
    if ru is not None and ru.status == "failed":
        return "failed"
    if kind is None:
        return "done"
    still = session.scalars(select(Anomaly.id).where(Anomaly.run_id == run_id, Anomaly.unit_id == unit_id,
                                                     Anomaly.kind == kind, Anomaly.status != "confirmed")).first()
    return "unchanged" if still is not None else "resolved"


def progress_context(request: Request, session: Session, run: Run) -> dict:
    """polling：背景程式是否正在執行這次分析（以背景狀態為準，不看資料庫的 status）。
    已完成的分析在背景重新抓取單位時不算執行中：結果頁照常顯示，進度改由各按鈕自己顯示。"""
    manager = request.app.state.run_manager
    refetching = manager.refetching(run.id) is not None
    rows = []
    for ru in session.scalars(select(RunUnit).where(RunUnit.run_id == run.id).order_by(RunUnit.id)):
        u = session.get(Unit, ru.unit_id)
        rows.append(dict(ru=ru, unit=u, status=UNIT_STATUS.get(ru.status, ru.status)))
    done = sum(1 for r in rows if r["ru"].status in ("done", "failed"))
    unfinished = sum(1 for r in rows if r["ru"].status != "done" and not (refetching and r["ru"].status in FETCHING))
    polling = manager.is_running(run.id) and not refetching
    return dict(run=run, rows=rows, done=done, total=len(rows), run_status=RUN_STATUS.get(run.status, run.status),
                polling=polling, refetching=refetching, unfinished=unfinished, busy=False,
                show_progress=polling or run.status != "done" or unfinished > 0,
                refetch_state=lambda unit_id, kind=None: refetch_state(request, session, run.id, unit_id, kind))


def get_run(session: Session, run_id: int) -> Run:
    run = session.get(Run, run_id)
    if run is None:
        raise HTTPException(404, "找不到這個分析")
    return run


@router.get("/runs/{run_id}/progress")
def progress(request: Request, run_id: int, session: Session = Depends(get_session)):
    ctx = progress_context(request, session, get_run(session, run_id))
    response = render(request, "_progress.html", **ctx)
    if not (ctx["polling"] or ctx["refetching"]):
        response.headers["HX-Refresh"] = "true"
    return response


@router.get("/runs/{run_id}/fetch")
def fetch_status(request: Request, run_id: int, session: Session = Depends(get_session)):
    """各單位的抓取狀態（Scopus 取 EID、SciVal 取指標）；分析完成後仍可查看。"""
    run = get_run(session, run_id)
    return render(request, "run_fetch.html", watch=watch_url(request, session, run.id),
                  **progress_context(request, session, run))


GROUP_TITLES = {"benchmark": "對標學校比較：{}", "college": "{}內系所比較", "custom": "自訂比較"}


def trend_context(session: Session, run: Run, explainer: Explainer, grp: int) -> dict:
    """逐年趨勢分頁：一次只顯示一個比較群組（全院分析時群組很多），群組內每個指標一張圖＋逐年數字表。"""
    groups = explainer.groups
    grp = grp if 0 <= grp < len(groups) else 0
    style = "bar" if get_setting(session, "report_trend_chart") == "bar" else "line"
    charts = []
    if groups:
        g = groups[grp]
        for ind_id in TREND_INDICATORS:
            chart = trend_chart(session, run.id, g.comparison, g.key, ind_id, explainer)
            if style == "bar":
                overall = ({r.unit_id: r.value for r in indicator_table(session, run.id, g.comparison, g.key,
                                                                        ind_id).rows}
                           if chart.indicator.aggregate == "mean" else None)
                svg = bar_svg(chart, overall)
            else:
                svg = trend_svg(chart)
            charts.append(dict(chart=chart, svg=svg, colors=web_colors(chart),
                               title=trend_label(chart.indicator), recent=ind_id in CITATION_BASED))
    # 群組選單：對標學校各系所歸在一個 optgroup，選項只寫系所名；院內、自訂各自一項
    menu: dict[str, list[tuple[int, str]]] = {}
    for i, g in enumerate(groups):
        bench = g.comparison == "benchmark"
        menu.setdefault("對標學校比較" if bench else "", []).append(
            (i, g.key if bench else GROUP_TITLES[g.comparison].format(g.key)))
    return dict(trend_groups=menu, trend_grp=grp,
                trend_charts=charts, fmt_trend=fmt_trend, recent_note=RECENT_NOTE,
                report_trends=get_setting(session, "report_trends"),
                report_trend_chart=style)


def result_context(session: Session, run: Run, ind: str, sel: str = "", grp: int = 0, view: str = "") -> dict:
    from app.web.routes.ai_summary import ai_context  # ai_summary 也用到本檔的 get_run，延後匯入避免循環

    explainer = Explainer(session, run.id)
    groups = explainer.groups
    colleges = list(dict.fromkeys(g.key for g in groups if g.comparison == "college"))
    if not colleges:
        colleges = list(dict.fromkeys(session.get(Unit, g.unit_ids[0]).ncu_college for g in groups
                                      if g.comparison == "benchmark" and session.get(Unit, g.unit_ids[0]).ncu_college))
    tables = []
    if ind in BY_ID:
        for g in groups:
            title = {"benchmark": f"對標學校比較：{g.key}",
                     "college": f"{g.key}內系所比較",
                     "custom": "自訂比較"}[g.comparison]
            tables.append((title, indicator_table(session, run.id, g.comparison, g.key, ind, explainer=explainer)))
    anomalies = []
    for a in session.scalars(select(Anomaly).where(Anomaly.run_id == run.id).order_by(Anomaly.status.desc(), Anomaly.id)):
        unit = session.get(Unit, a.unit_id) if a.unit_id else None
        anomalies.append(dict(a=a, unit=unit, kind=KIND_LABELS.get(a.kind, a.kind), hint=KIND_HINTS.get(a.kind)))
    return dict(
        indicators=INDICATORS, ind=ind, indicator=BY_ID.get(ind), tables=tables,
        summaries=[(c, summary_table(session, run.id, c, explainer)) for c in colleges],
        # 有單位正在（重新）抓取時，它暫時沒有重算值，其他單位的名次也跟著變，比對結果沒有意義
        mismatches=[] if any(ru.status not in ("done", "failed") for ru in explainer.run_units.values()) else
        [dict(e=e, label=explainer.label(e.where[0]), indicator=BY_ID[e.where[2]].label)
         for e in explainer.mismatches()],
        summary_labels={i: BY_ID[i].label for i in SUMMARY_INDICATORS},
        anomalies=anomalies, open_anomalies=sum(1 for x in anomalies if x["a"].status != "confirmed"),
        notes=json.loads(run.notes_json or "{}"), fmt=fmt,
        report_depts=RunConfig.from_json(run.scope_json).ncu_depts,
        funding=[(t, funding_notes(t)) for t in (funding_table(session, run, c) for c in run_colleges(session, run))]
        if ind == "funding" else [],
        money=money, count_text=count_text, funding_cell=funding_cell,
        college_names=run_colleges(session, run),
        # 已產生且仍是最新的全院總結才能下載；其餘學院只列名稱
        college_ready={c for c in run_colleges(session, run) if _ai_text(session, run, "college", c) is not None}
        if ind == "downloads" else set(),
        **(ai_context(session, run, sel, view) if ind == "ai" else {}),
        **(trend_context(session, run, explainer, grp) if ind == "trend" else {}),
    )


@router.get("/runs/{run_id}")
def run_detail(request: Request, run_id: int, ind: str = "summary", busy: int = 0, hl: int = 0, sel: str = "",
               grp: int = 0, view: str = "", session: Session = Depends(get_session)):
    run = get_run(session, run_id)
    ctx = progress_context(request, session, run)
    ctx["busy"], ctx["hl"], ctx["watch"] = bool(busy), hl, watch_url(request, session, run.id)
    if run.status == "done":
        if ind == "ai":
            from app.web.routes.ai_summary import ai_progress_context

            # 先決定是否輪詢，避免讀到舊總結後工作剛好完成，頁面卻停止更新。
            ctx.update(ai_progress_context(request, run))
        ctx.update(result_context(session, run, ind, sel, grp, view))
    return render(request, "run_detail.html", **ctx)


@router.post("/runs/{run_id}/report-trends")
async def save_report_trends(request: Request, run_id: int, grp: int = 0, session: Session = Depends(get_session)):
    """系所簡報是否加入逐年趨勢章；是全系統的設定，之後下載的每份系所簡報都適用。"""
    get_run(session, run_id)
    form = await request.form()
    set_setting(session, "report_trends", form.get("report_trends") == "1")
    return RedirectResponse(f"/runs/{run_id}?ind=trend&grp={grp}", status_code=303)


@router.post("/runs/{run_id}/report-trend-chart")
async def save_report_trend_chart(request: Request, run_id: int, grp: int = 0,
                                  session: Session = Depends(get_session)):
    """逐年趨勢章的圖表樣式：線圖或直條圖（研發處過往簡報樣式）；全系統的設定。"""
    get_run(session, run_id)
    form = await request.form()
    set_setting(session, "report_trend_chart", "bar" if form.get("report_trend_chart") == "bar" else "line")
    return RedirectResponse(f"/runs/{run_id}?ind=trend&grp={grp}", status_code=303)


@router.get("/runs/{run_id}/evidence")
def evidence(request: Request, run_id: int, unit: int = 0, cmp: str = "", ind: str = "", col: str = "",
             fund: str = "", college: str = "", session: Session = Depends(get_session)):
    """逐格來源明細（點擊可查的格子）：逐篇論文、教育部教師數或同組名次；fund 為計畫經費表的格子。"""
    run = get_run(session, run_id)
    if fund:
        return _funding_evidence(request, session, run, college, unit, fund)
    explainer = Explainer(session, run.id)
    if (ind not in BY_ID or col not in columns_of(BY_ID[ind]) or unit not in explainer.run_units
            or (unit, cmp, ind) not in explainer.results):
        return render(request, "_evidence_drawer.html", status_code=404, e=None)
    e = explainer.cell(unit, cmp, ind, col)
    ctx = dict(e=e, run=run, kind=e.drill.kind if e.drill else None)
    if ctx["kind"] == "papers":
        papers = evidence_papers(session, run.id, unit)
        field = e.drill.filter
        if field in ("fwci", "citations"):  # 數值欄由高到低，無值的排最後
            papers.sort(key=lambda p: (getattr(p.metrics, field) is None, -(getattr(p.metrics, field) or 0)))
        elif field:  # 判定欄：被算進去的排前面
            papers.sort(key=lambda p: not getattr(p.metrics, field))
        ctx.update(papers=papers, field=field, hit=field not in (None, "fwci", "citations"))
    elif ctx["kind"] == "teachers":
        ru = explainer.run_units[unit]
        details = ru.publication_teacher_details
        if not details and ru.teacher_detail_json:
            details = [json.loads(ru.teacher_detail_json)]
        ctx.update(details=details)
    elif ctx["kind"] == "group":
        ctx.update(group=explainer.group_rows(unit, cmp, ind))
    return render(request, "_evidence_drawer.html", fmt=fmt, **ctx)


def _funding_evidence(request: Request, session: Session, run, college: str, unit: int, column: str):
    """計畫經費表的明細：教師數 (D) 列各學年度的教育部對應；師均經費另列計入的計畫。"""
    row = None
    if column in ("teachers", "per_faculty") and college in run_colleges(session, run):
        table = funding_table(session, run, college)
        row = next((r for r in table.rows if r.unit_id == unit), None)
    if row is None:
        return render(request, "_evidence_drawer.html", status_code=404, e=None)
    return render(request, "_evidence_drawer.html", e=funding_cell(table, row, column), run=run, kind="teachers",
                  details=[p.detail for p in row.teacher_parts if p.detail],
                  projects=row.projects if column == "per_faculty" else None, money=money)


@router.post("/runs/{run_id}/anomalies/{anomaly_id}")
async def resolve(request: Request, run_id: int, anomaly_id: int, session: Session = Depends(get_session)):
    form = await request.form()
    a = session.get(Anomaly, anomaly_id)
    if a is None or a.run_id != run_id:
        raise HTTPException(404, "找不到這個待確認項目")
    resolve_anomaly(session, anomaly_id, str(form.get("note", "")))
    return RedirectResponse(f"/runs/{run_id}?ind=anomalies", status_code=303)


@router.post("/runs/{run_id}/notes")
async def save_notes(request: Request, run_id: int, session: Session = Depends(get_session)):
    form = await request.form()
    run = get_run(session, run_id)
    notes = json.loads(run.notes_json or "{}")
    notes["extra"] = str(form.get("extra", "")).strip()
    run.notes_json = json.dumps(notes, ensure_ascii=False)
    session.commit()
    return RedirectResponse(f"/runs/{run_id}?ind=notes", status_code=303)


def back_to(request: Request, run_id: int) -> str:
    """從分析頁面操作時回到分析頁面，其餘回首頁。"""
    return f"/runs/{run_id}" if request.query_params.get("from") == "run" else "/"


# 背景任務要建立在 event loop 上，所以這些路由必須是 async def
@router.post("/runs/{run_id}/pause")
async def pause(request: Request, run_id: int, session: Session = Depends(get_session)):
    get_run(session, run_id)
    await request.app.state.run_manager.pause(run_id)
    return RedirectResponse(back_to(request, run_id), status_code=303)


@router.post("/runs/{run_id}/stop")
async def stop(request: Request, run_id: int, session: Session = Depends(get_session)):
    get_run(session, run_id)
    await request.app.state.run_manager.stop(run_id)
    return RedirectResponse(back_to(request, run_id), status_code=303)


@router.post("/runs/{run_id}/resume")
async def resume(request: Request, run_id: int, home: bool = False, session: Session = Depends(get_session)):
    """home=1：從首頁按「繼續」，回首頁看儀表板。"""
    get_run(session, run_id)
    started = request.app.state.run_manager.resume(run_id)
    if home:
        return RedirectResponse("/", status_code=303)
    return RedirectResponse(f"/runs/{run_id}" + ("" if started else "?busy=1"), status_code=303)


def _refetch_button(request: Request, session: Session, run_id: int, unit_id: int, busy: bool = False,
                    watch: str | None = None, kind: str | None = None):
    return render(request, "_refetch_button.html", run_id=run_id, unit_id=unit_id, new_watch=watch, kind=kind,
                  state="busy" if busy else refetch_state(request, session, run_id, unit_id, kind))


@router.post("/runs/{run_id}/units/{unit_id}/refetch")
async def refetch(request: Request, run_id: int, unit_id: int, kind: str | None = None,
                  session: Session = Depends(get_session)):
    """在背景重新抓取，按鈕原地換成進度；同一分析可以連續按多個，依序處理。"""
    get_run(session, run_id)
    started = request.app.state.run_manager.refetch_unit(run_id, unit_id)
    if request.headers.get("HX-Request"):
        return _refetch_button(request, session, run_id, unit_id, busy=not started,
                               watch=watch_url(request, session, run_id), kind=kind)
    return RedirectResponse(f"/runs/{run_id}" + ("" if started else "?busy=1"), status_code=303)


@router.get("/runs/{run_id}/units/{unit_id}/refetch")
def refetch_status(request: Request, run_id: int, unit_id: int, kind: str | None = None,
                   session: Session = Depends(get_session)):
    get_run(session, run_id)
    return _refetch_button(request, session, run_id, unit_id, kind=kind)


PPTX_TYPE = "application/vnd.openxmlformats-officedocument.presentationml.presentation"


def _done_run(session: Session, run_id: int) -> Run:
    run = get_run(session, run_id)
    if run.status != "done":
        raise HTTPException(409, "分析尚未完成，無法產出報告")
    return run


def _ai_text(session: Session, run: Run, kind: str, key: str) -> SummaryDraft | None:
    """AI 總結不能影響原本的下載：任何失敗都記錄後當作沒有。"""
    try:
        return fresh_text(session, run, kind, key)
    except Exception:
        log.exception("讀取 AI 總結失敗：分析 %s、%s %s", run.id, kind, key)
        return None


def write_dept_zip(session: Session, settings, run_id: int, progress: Callable[[int, int], None] = lambda d, t: None):
    """產生各系所簡報並壓縮成 zip；progress(完成份數, 總份數)。"""
    run = _done_run(session, run_id)
    depts = RunConfig.from_json(run.scope_json).ncu_depts
    zip_path = export_path(settings, run_id, f"{run.period_from}-{run.period_to}各系所論文表現分析.zip")
    progress(0, len(depts))
    with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED) as zf:
        for i, dept in enumerate(depts, 1):
            name = report_filename(session, run_id, dept)
            path = build_dept_report(session, run_id, dept, export_path(settings, run_id, name),
                                     ai_text=_ai_text(session, run, "dept", dept))
            zf.write(path, name)
            progress(i, len(depts))
    record_export(session, run_id, "pptx_zip", zip_path)
    return zip_path


def _package_report(session: Session, run: Run, dept: str, folder: Path) -> Path:
    """資料包中的系所簡報：與單獨下載的簡報相同（含已確認的 AI 總結）。"""
    return build_dept_report(session, run.id, dept, folder / report_filename(session, run.id, dept),
                             ai_text=_ai_text(session, run, "dept", dept))


def write_dept_package_zip(session: Session, settings, run_id: int, dept: str,
                           progress: Callable[[int, int], None] = lambda d, t: None) -> Path:
    run = _done_run(session, run_id)
    if dept not in RunConfig.from_json(run.scope_json).ncu_depts:
        raise HTTPException(404, "這次分析沒有這個系所")
    path = write_dept_package(session, settings, run, dept, _package_report, progress)
    record_export(session, run_id, "package", path)
    return path


def write_all_packages_zip(session: Session, settings, run_id: int,
                           progress: Callable[[int, int], None] = lambda d, t: None) -> Path:
    path = write_all_packages(session, settings, _done_run(session, run_id), _package_report, progress)
    record_export(session, run_id, "package_zip", path)
    return path


@router.get("/runs/{run_id}/pptx.zip")
def download_all_pptx(request: Request, run_id: int, session: Session = Depends(get_session)):
    zip_path = write_dept_zip(session, request.app.state.settings, run_id)
    return FileResponse(zip_path, media_type="application/zip", filename=zip_path.name)


@router.get("/runs/{run_id}/pptx/{ncu_dept}")
def download_pptx(request: Request, run_id: int, ncu_dept: str, session: Session = Depends(get_session)):
    run = _done_run(session, run_id)
    if ncu_dept not in RunConfig.from_json(run.scope_json).ncu_depts:
        raise HTTPException(404, "這次分析沒有這個系所")
    name = report_filename(session, run_id, ncu_dept)
    path = build_dept_report(session, run_id, ncu_dept, export_path(request.app.state.settings, run_id, name),
                             ai_text=_ai_text(session, run, "dept", ncu_dept))
    record_export(session, run_id, "pptx", path)
    return FileResponse(path, media_type=PPTX_TYPE, filename=name)


def dept_builder(session: Session, run_id: int, ncu_dept: str) -> ReportBuilder:
    """組好的系所簡報（預覽與版面編輯用，與下載同一份內容）。"""
    run = _done_run(session, run_id)
    if ncu_dept not in RunConfig.from_json(run.scope_json).ncu_depts:
        raise HTTPException(404, "這次分析沒有這個系所")
    builder = ReportBuilder(session, run_id, ncu_dept, _ai_text(session, run, "dept", ncu_dept))
    builder.compose()
    return builder


@router.get("/runs/{run_id}/preview/dept/{ncu_dept}")
def preview_pptx(request: Request, run_id: int, ncu_dept: str, session: Session = Depends(get_session)):
    """下載頁右側的簡報預覽：與下載的簡報同一份內容，不存檔。"""
    return render(request, "_deck_preview.html", slides=deck_preview(dept_builder(session, run_id, ncu_dept).prs))


@router.get("/runs/{run_id}/xlsx")
def download_xlsx(request: Request, run_id: int, session: Session = Depends(get_session)):
    run = _done_run(session, run_id)
    name = f"{run.period_from}-{run.period_to}論文指標分析_run{run_id}.xlsx"
    path = build_run_workbook(session, run_id, export_path(request.app.state.settings, run_id, name))
    record_export(session, run_id, "xlsx", path)
    return FileResponse(path, filename=name,
                        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
