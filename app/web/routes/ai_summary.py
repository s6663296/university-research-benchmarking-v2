"""AI 總結：分頁、背景產生、人工修改、前期設定與全院總結下載。"""

import zipfile
from collections.abc import Callable
from urllib.parse import quote

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse, RedirectResponse
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.ai import chart_images, charts as ai_charts, service
from app.reports.emphasis import emphasis, strip_bullet
from app.ai.baseline import baseline_choices, baseline_for
from app.ai.inputs import college_depts
from app.db.models import AiChartNote, AiSummary, Run
from app.funding.service import run_colleges
from app.reports.college_report import CollegeReportBuilder, build_college_report, college_report_filename
from app.reports.exports import export_path, record_export
from app.reports.slide_preview import deck_preview
from app.web.chart_slides import STYLES as CHART_STYLES, slides as chart_slides
from app.web.deps import get_session, render
from app.web.routes.runs import PPTX_TYPE, _done_run, get_run

router = APIRouter()

KIND_LABELS = {"dept": "系所", "college": "學院", "charts": "圖表分析"}
NEED_SUMMARY = "請先產生並確認全院總結"


# 清單上的狀態：(簡短標籤, 樣式)
STATUS = {"none": ("未產生", "none"), "fresh": ("已產生", "ok"), "edited": ("已修改", "ok"), "stale": ("過時", "stale")}
STALE_TEXT = "資料已更新，總結可能過時"
MAX_REFINEMENT_LENGTH = 2000


def _sel(kind: str, key: str) -> str:
    return f"{kind}:{quote(key)}"


def _back(run_id: int, kind: str | None = None, key: str | None = None, view: str = "") -> RedirectResponse:
    """回到 AI 總結分頁；有指定對象時停在同一份（圖表分析的操作停在圖表分頁）。"""
    url = f"/runs/{run_id}?ind=ai" + (f"&sel={_sel(kind, key)}" if kind else "") + (f"&view={view}" if view else "")
    return RedirectResponse(url, status_code=303)


def bullets(text: str | None) -> list[list[tuple[str, bool]]]:
    """每行一點；去掉開頭的項目符號，每點拆成 (文字, 是否紅字) 片段（**包起來的是紅字**）。"""
    return [emphasis(strip_bullet(line)) for line in (text or "").splitlines() if line.strip()]


def ai_context(session: Session, run: Run, sel: str = "", view: str = "") -> dict:
    """view="charts" 時右邊顯示該系所的圖表分析，否則顯示總結與建議。"""
    saved = {(r.kind, r.key): r for r in session.scalars(select(AiSummary).where(AiSummary.run_id == run.id))}
    charted = set(session.scalars(select(AiChartNote.key).where(AiChartNote.run_id == run.id)))
    targets = service.targets(session, run)
    targets = [t for t in targets if t[0] == "college"] + [t for t in targets if t[0] != "college"]  # 學院在前
    rows = []
    for kind, key in targets:
        row = saved.get((kind, key))
        if row is None:
            state = "none"
        elif not service.is_fresh(session, row):
            state = "stale"
        else:
            state = "edited" if row.edited else "fresh"
        label, css = STATUS[state]
        rows.append(dict(kind=kind, key=key, kind_label=KIND_LABELS[kind], row=row, state=state,
                         status=label, css=css, stale=state == "stale", sel=_sel(kind, key),
                         has_charts=kind == "dept" and key in charted))
    current = next((r for r in rows if r["sel"] == quote(sel, safe=":")), rows[0] if rows else None)
    if current is not None:  # 只為顯示中的那份查前期，清單不必每列都查
        kind, key = current["kind"], current["key"]
        current["title"] = f"{key}全院總結" if kind == "college" else f"{key}總結與建議"
        current["base"] = baseline_for(session, run, key) if kind == "dept" else None
        current["base_periods"] = _base_periods(session, run, kind, key, current["base"])
        row = current["row"]
        for field in ("summary", "challenges", "comparison", "rival_changes"):
            current[field] = bullets(getattr(row, field) if row else None)
        current["view"] = "charts" if view == "charts" and kind == "dept" else "summary"
        if current["view"] == "charts":  # 圖表要載入逐篇資料，只在圖表分頁才畫
            current["charts"] = charts_context(session, run, key)
    return dict(ai_rows=rows, ai_current=current, ai_stale_text=STALE_TEXT,
                baseline_options=baseline_choices(session, run), ai_refine_limit=MAX_REFINEMENT_LENGTH)


def _base_periods(session: Session, run: Run, kind: str, key: str, base: Run | None) -> list[str]:
    """「與前期比較」旁標的前期年份。全院總結由各系所自己的前期組成（自動模式下可能不只一個期間）。"""
    if kind == "dept":
        bases = [base] if base else []
    else:
        bases = [b for d in college_depts(session, run, key) if (b := baseline_for(session, run, d))]
    return list(dict.fromkeys(f"{b.period_from}–{b.period_to}" for b in bases))


def charts_context(session: Session, run: Run, dept: str) -> dict:
    """圖表分析：已產生時依存下的說明與重點畫出各頁圖片；資料改過就標為過時（仍照舊文字顯示）。"""
    row = ai_charts.get(session, run.id, dept)
    if row is None:
        return dict(row=None, slides=[], stale=False)
    data = ai_charts.chart_data(session, run, dept)
    notes = ai_charts.notes_of(row)
    # 逐年趨勢的折線圖與長條圖都畫好，由頁面上的切換決定顯示哪一種（不必重新載入）
    return dict(row=row, notes=notes, slides=chart_slides(data, notes, tuple(CHART_STYLES)), styles=CHART_STYLES, stale=not ai_charts.is_fresh(session, row, data),
                label=ai_charts.label, has_period=data.table is not None,
                deck=chart_images.status(session, row, run.id, dept), style_labels=CHART_STYLES)


def ai_progress_context(request: Request, run: Run) -> dict:
    jobs = request.app.state.ai_jobs
    state = jobs.state(run.id)
    return dict(run=run, ai_state=state, ai_polling=jobs.is_running(run.id),
                ai_errors=[(KIND_LABELS[k], key, msg) for (k, key), msg in state.errors.items()] if state else [])


@router.get("/runs/{run_id}/ai/progress")
def ai_progress(request: Request, run_id: int, session: Session = Depends(get_session)):
    ctx = ai_progress_context(request, _done_run(session, run_id))
    response = render(request, "_ai_progress.html", **ctx)
    if not ctx["ai_polling"]:
        response.headers["HX-Refresh"] = "true"  # 完成後重新載入，才看得到新的文字
    return response


@router.post("/runs/{run_id}/ai/generate")
async def generate_all(request: Request, run_id: int, session: Session = Depends(get_session)):
    _done_run(session, run_id)
    request.app.state.ai_jobs.start(run_id)
    return _back(run_id)


@router.post("/runs/{run_id}/ai/generate/{kind}/{key}")
async def generate_one(request: Request, run_id: int, kind: str, key: str, session: Session = Depends(get_session)):
    run = _done_run(session, run_id)
    if (kind, key) not in service.targets(session, run):
        raise HTTPException(404, "找不到這個總結對象")
    request.app.state.ai_jobs.start(run_id, only=(kind, key))
    return _back(run_id, kind, key)


@router.post("/runs/{run_id}/ai/refine/{kind}/{key}")
async def refine_summary(request: Request, run_id: int, kind: str, key: str,
                         session: Session = Depends(get_session)):
    run = _done_run(session, run_id)
    if (kind, key) not in service.targets(session, run):
        raise HTTPException(404, "找不到這個總結對象")
    instruction = (await request.form()).get("instruction")
    if not isinstance(instruction, str) or not instruction.strip():
        raise HTTPException(400, "請輸入微調要求")
    instruction = instruction.strip()
    if len(instruction) > MAX_REFINEMENT_LENGTH:
        raise HTTPException(400, f"微調要求最多 {MAX_REFINEMENT_LENGTH} 字")
    if not request.app.state.ai_jobs.start(run_id, only=(kind, key), instruction=instruction):
        raise HTTPException(409, "AI 工作處理中，請稍後再試")
    return _back(run_id, kind, key)


@router.post("/runs/{run_id}/ai/charts/generate")
async def generate_all_charts(request: Request, run_id: int, session: Session = Depends(get_session)):
    _done_run(session, run_id)
    request.app.state.ai_jobs.start(run_id, all_charts=True)
    return _back(run_id)


@router.post("/runs/{run_id}/ai/charts/generate/{dept}")
async def generate_charts(request: Request, run_id: int, dept: str, session: Session = Depends(get_session)):
    run = _done_run(session, run_id)
    if ("dept", dept) not in service.targets(session, run):
        raise HTTPException(404, "找不到這個系所")
    request.app.state.ai_jobs.start(run_id, only=("charts", dept))
    return _back(run_id, "dept", dept, "charts")


def _lines(text: str) -> list[str]:
    return [line for line in (strip_bullet(x) for x in text.splitlines()) if line]


@router.post("/runs/{run_id}/ai/charts/{note_id}")
async def save_charts(request: Request, run_id: int, note_id: int, session: Session = Depends(get_session)):
    """人工修改圖表說明（每行一點）與重點；表單欄位依存下的指標產生，沒送出的欄位維持原樣。"""
    _done_run(session, run_id)
    row = session.get(AiChartNote, note_id)
    if row is None or row.run_id != run_id:
        raise HTTPException(404, "找不到這筆圖表分析")
    form = await request.form()
    notes = ai_charts.notes_of(row)
    for chart in notes["charts"]:
        ind = chart["indicator"]
        if f"notes_{ind}" in form:
            chart["notes"] = _lines(str(form[f"notes_{ind}"]))
        if f"highlight_{ind}" in form:
            chart["highlight"] = strip_bullet(str(form[f"highlight_{ind}"])) or None
    if notes["period"] is not None:
        for field in ("notes", "highlights"):
            if f"period_{field}" in form:
                notes["period"][field] = _lines(str(form[f"period_{field}"]))
    ai_charts.save_edit(session, note_id, notes)
    return _back(run_id, "dept", row.key, "charts")


def _chart_note(session: Session, run_id: int, note_id: int) -> AiChartNote:
    _done_run(session, run_id)
    row = session.get(AiChartNote, note_id)
    if row is None or row.run_id != run_id:
        raise HTTPException(404, "找不到這筆圖表分析")
    return row


@router.post("/runs/{run_id}/ai/charts/{note_id}/deck-images")
async def put_chart_images(request: Request, run_id: int, note_id: int, session: Session = Depends(get_session)):
    """「放入簡報」：瀏覽器把目前畫法的各頁圖片轉成 PNG 送來（JSON：style、images=[{title, png}]），整組取代。"""
    row = _chart_note(session, run_id, note_id)
    try:
        body = await request.json()
        items = [(str(i.get("title", "")), chart_images.decode(str(i["png"]))) for i in body.get("images") or []]
        chart_images.save(session, row, str(body.get("style", "")), items)
    except (chart_images.ImageError, KeyError, TypeError, AttributeError, ValueError) as e:
        msg = str(e) if isinstance(e, chart_images.ImageError) else "上傳的資料格式不正確"
        return JSONResponse({"ok": False, "error": msg}, status_code=400)
    return JSONResponse({"ok": True, "count": len(items)})


@router.post("/runs/{run_id}/ai/charts/{note_id}/deck-images/remove")
def remove_chart_images(run_id: int, note_id: int, session: Session = Depends(get_session)):
    row = _chart_note(session, run_id, note_id)
    chart_images.remove(session, run_id, row.key)
    return _back(run_id, "dept", row.key, "charts")


@router.post("/runs/{run_id}/ai/summaries/{summary_id}")
async def save_summary(request: Request, run_id: int, summary_id: int, session: Session = Depends(get_session)):
    _done_run(session, run_id)
    row = session.get(AiSummary, summary_id)
    if row is None or row.run_id != run_id:
        raise HTTPException(404, "找不到這筆總結")
    form = await request.form()
    text = str(form.get("summary", "")).strip()
    if not text:
        raise HTTPException(400, "總結不能是空白")
    def optional(name: str) -> str | None:
        return str(form.get(name, "")).strip() or None

    service.save_edit(session, summary_id, text, optional("comparison"),
                      optional("challenges"), optional("rival_changes"))
    return _back(run_id, row.kind, row.key)


@router.post("/runs/{run_id}/ai/baseline")
async def set_baseline(request: Request, run_id: int, session: Session = Depends(get_session)):
    run = _done_run(session, run_id)
    value = str((await request.form()).get("baseline", "")).strip()
    if not value:
        run.ai_baseline_run_id = None
    else:
        if not value.isdigit() or int(value) not in {r.id for r in baseline_choices(session, run)}:
            raise HTTPException(400, "這個前期分析不能選用")
        run.ai_baseline_run_id = int(value)
    session.commit()  # 不自動重新產生；既有文字的指紋含前期，會顯示為過時
    return _back(run_id)


def _fresh_college(session: Session, run: Run, college: str):
    return service.fresh_text(session, run, "college", college)


def write_college_zip(session: Session, settings, run_id: int,
                      progress: Callable[[int, int], None] = lambda d, t: None):
    """產生各學院的全院總結簡報並壓縮成 zip；progress(完成份數, 總份數)。"""
    run = _done_run(session, run_id)
    texts = [(c, t) for c in run_colleges(session, run) if (t := _fresh_college(session, run, c)) is not None]
    if not texts:
        raise HTTPException(409, NEED_SUMMARY)
    zip_path = export_path(settings, run_id, f"{run.period_from}-{run.period_to}各學院論文指標全院總結.zip")
    progress(0, len(texts))
    with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED) as zf:
        for i, (college, text) in enumerate(texts, 1):
            name = college_report_filename(run, college)
            zf.write(build_college_report(session, run_id, college, text, export_path(settings, run_id, name)), name)
            progress(i, len(texts))
    record_export(session, run_id, "college_pptx_zip", zip_path)
    return zip_path


@router.get("/runs/{run_id}/college-summary.zip")
def download_college_zip(request: Request, run_id: int, session: Session = Depends(get_session)):
    zip_path = write_college_zip(session, request.app.state.settings, run_id)
    return FileResponse(zip_path, media_type="application/zip", filename=zip_path.name)


def college_builder(session: Session, run_id: int, college: str) -> CollegeReportBuilder:
    """組好的全院總結簡報（預覽與版面編輯用）。"""
    run = _done_run(session, run_id)
    if college not in run_colleges(session, run):
        raise HTTPException(404, "這次分析沒有這個學院")
    text = _fresh_college(session, run, college)
    if text is None:
        raise HTTPException(409, NEED_SUMMARY)
    builder = CollegeReportBuilder(session, run_id, college, text)
    builder.compose()
    return builder


@router.get("/runs/{run_id}/preview/college/{college}")
def preview_college(request: Request, run_id: int, college: str, session: Session = Depends(get_session)):
    """下載頁右側的全院總結簡報預覽。"""
    return render(request, "_deck_preview.html", slides=deck_preview(college_builder(session, run_id, college).prs))


@router.get("/runs/{run_id}/college-summary/{college}")
def download_college(request: Request, run_id: int, college: str, session: Session = Depends(get_session)):
    run = _done_run(session, run_id)
    if college not in run_colleges(session, run):
        raise HTTPException(404, "這次分析沒有這個學院")
    text = _fresh_college(session, run, college)
    if text is None:
        raise HTTPException(409, NEED_SUMMARY)
    name = college_report_filename(run, college)
    path = build_college_report(session, run_id, college, text, export_path(request.app.state.settings, run_id, name))
    record_export(session, run_id, "college_pptx", path)
    return FileResponse(path, media_type=PPTX_TYPE, filename=name)
