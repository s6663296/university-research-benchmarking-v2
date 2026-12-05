"""簡報版面編輯：預覽上的單頁編輯片段、框與字級的更新、還原與版型。

版面是全域的（存在設定 deck_layout），套用到所有系所與全院簡報；編輯時看的是目前選取的那份簡報。
"""

import json

from fastapi import APIRouter, Depends, HTTPException, Request
from sqlalchemy.orm import Session

from app.db.settings_store import get_setting, set_setting
from app.reports.deck_layout import (FONT_KINDS, ROLE_LABELS, ROLES, SLIDE_W, Box, Layout, clean_layout, reset_box,
                                     set_box, set_font, set_hidden)
from app.reports.pptx_report import DeckBuilder
from app.reports.slide_preview import deck_preview
from app.web.deps import get_session, render
from app.web.routes.ai_summary import college_builder
from app.web.routes.runs import dept_builder

router = APIRouter()

DECKS = {"dept": dept_builder, "college": college_builder}
FONT_SAMPLE_PT = {"title": 26, "body": 12, "table": 16}    # 面板上代表該類的字級


def _build(session: Session, run_id: int, deck: str, name: str) -> DeckBuilder:
    if deck not in DECKS:
        raise HTTPException(404, "沒有這種簡報")
    return DECKS[deck](session, run_id, name)


def _find(builder: DeckBuilder, page: str | None, part: int) -> int:
    """要編輯的投影片：同一邏輯頁（頁鍵＋續頁序號）→ 同頁鍵第一張 → 第一張內容頁。"""
    refs = builder.page_refs
    for want in ((page, part), (page, 0)):
        for i, ref in enumerate(refs):
            if ref and (ref.key, ref.part) == want:
                return i
    return next(i for i, ref in enumerate(refs) if ref)


def _cq(emu: int) -> str:
    return f"{emu / SLIDE_W * 100:.3f}cqw"


def editor_context(session: Session, run_id: int, deck: str, name: str, page: str | None, part: int) -> dict:
    builder = _build(session, run_id, deck, name)
    index = _find(builder, page, part)
    ref = builder.page_refs[index]
    layout: Layout = builder.layout
    present = {s.name for s in builder.prs.slides[index].shapes}
    boxes = []
    for page_type in ("common", ref.type):
        for role in ROLES[page_type]:
            full = f"{page_type}/{role}"
            if full not in present:
                continue
            box = layout.box(page_type, role, ref.key)
            boxes.append(dict(role=full, page_type=page_type, name=role, emu=box,
                              style=f"left:{_cq(box.x)};top:{_cq(box.y)};width:{_cq(box.w)};height:{_cq(box.h)}",
                              layer=layout.layer(page_type, role, ref.key),
                              issue=builder.issues.get(index, {}).get(full, "")))
    pages = []
    for i, r in enumerate(builder.page_refs):
        if r:
            title = builder.prs.slides[i].shapes.title
            pages.append(dict(key=r.key, part=r.part, label=f"{i + 1}. {title.text_frame.text if title else ''}"))
    presets = get_setting(session, "deck_layout_presets")
    preset = get_setting(session, "deck_layout_preset")
    return dict(slide=deck_preview(builder.prs, index)[0], number=index + 1, total=len(builder.prs.slides),
                ref=ref, boxes=boxes, pages=pages,
                removed=[dict(role=r, page_type=r.partition("/")[0], name=r.partition("/")[2],
                              label=ROLE_LABELS[r.partition("/")[2]]) for r in builder.removed.get(index, [])], run_id=run_id, deck=deck, deck_name=name,
                fonts=[dict(kind=k, pct=round(layout.scale(k) * 100), pt=round(FONT_SAMPLE_PT[k] * layout.scale(k), 1))
                       for k in FONT_KINDS],
                presets=sorted(presets), preset=preset,
                modified=bool(preset) and clean_layout(presets.get(preset)) != layout.raw,
                layout=layout.raw)


def render_editor(request: Request, session: Session, run_id: int, deck: str, name: str, page: str | None,
                  part: int):
    return render(request, "_deck_editor.html", **editor_context(session, run_id, deck, name, page, part))


@router.get("/runs/{run_id}/deck-editor/{deck}/{name}")
def deck_editor(request: Request, run_id: int, deck: str, name: str, page: str | None = None, part: int = 0,
                session: Session = Depends(get_session)):
    return render_editor(request, session, run_id, deck, name, page, part)


async def _form(request: Request) -> dict:
    form = await request.form()
    return {k: str(v) for k, v in form.items()}


def _save_and_render(request: Request, session: Session, form: dict, raw: dict | None = None):
    """存檔（raw 為 None 表示不改版面），再回傳同一邏輯頁重組後的編輯片段。"""
    try:
        run_id, part = int(form["run_id"]), int(form.get("part") or 0)
    except (KeyError, ValueError):
        raise HTTPException(400, "缺少簡報資訊")
    if raw is not None:
        set_setting(session, "deck_layout", clean_layout(raw))
    return render_editor(request, session, run_id, form.get("deck", ""), form.get("name", ""),
                         form.get("page") or None, part)


def _role(form: dict) -> tuple[str, str]:
    page_type, role = form.get("page_type", ""), form.get("role", "")
    if role not in ROLES.get(page_type, {}):
        raise HTTPException(400, "沒有這個框")
    return page_type, role


def _current(session: Session) -> dict:
    return clean_layout(get_setting(session, "deck_layout"))


@router.post("/deck-layout/box")
async def update_box(request: Request, session: Session = Depends(get_session)):
    """拖拉或縮放一個框；scope=type 改同類頁面（並移除此頁的單頁設定），scope=page 只改此頁。"""
    form = await _form(request)
    page_type, role = _role(form)
    try:
        box = Box(*(int(float(form[k])) for k in "xywh"))
    except (KeyError, ValueError):
        raise HTTPException(400, "框的位置不正確")
    scope = "page" if form.get("scope") == "page" else "type"
    return _save_and_render(request, session, form,
                            set_box(_current(session), page_type, role, form.get("page"), scope, box))


@router.post("/deck-layout/hide")
async def hide(request: Request, session: Session = Depends(get_session)):
    """hidden=1 移除元件（範圍依 scope）；hidden=0 還原，還原的是設定移除的那一層。"""
    form = await _form(request)
    page_type, role = _role(form)
    raw, page = _current(session), form.get("page")
    if form.get("hidden") == "1":
        scope = "page" if form.get("scope") == "page" else "type"
        return _save_and_render(request, session, form, set_hidden(raw, page_type, role, page, scope, True))
    layer = Layout(raw).layer(page_type, role, page)
    return _save_and_render(request, session, form,
                            set_hidden(raw, page_type, role, page, "page" if layer == "page" else "type", False))


@router.post("/deck-layout/font")
async def update_font(request: Request, session: Session = Depends(get_session)):
    form = await _form(request)
    if form.get("kind") not in FONT_KINDS:
        raise HTTPException(400, "沒有這種字級")
    try:
        pct = float(form["pct"])
    except (KeyError, ValueError):
        raise HTTPException(400, "字級不正確")
    return _save_and_render(request, session, form, set_font(_current(session), form["kind"], pct))


@router.post("/deck-layout/reset")
async def reset(request: Request, session: Session = Depends(get_session)):
    """all=1 還原全部；否則還原一個框的一層（單頁設定 → 同類頁面 → 預設）。"""
    form = await _form(request)
    if form.get("all") == "1":
        return _save_and_render(request, session, form, {})
    page_type, role = _role(form)
    return _save_and_render(request, session, form, reset_box(_current(session), page_type, role, form.get("page")))


@router.post("/deck-layout/replace")
async def replace(request: Request, session: Session = Depends(get_session)):
    """整份版面換成指定內容（復原上一步用）。"""
    form = await _form(request)
    try:
        raw = json.loads(form.get("layout", ""))
    except ValueError:
        raise HTTPException(400, "版面資料不正確")
    return _save_and_render(request, session, form, raw)


def _preset_name(form: dict) -> str:
    name = form.get("preset_name", "").strip()
    if not name:
        raise HTTPException(400, "請輸入版型名稱")
    return name


@router.post("/deck-layout/presets/save")
async def save_preset(request: Request, session: Session = Depends(get_session)):
    """目前版面另存成版型；名稱已存在時要 overwrite=1 才覆寫。"""
    form = await _form(request)
    name = _preset_name(form)
    presets = get_setting(session, "deck_layout_presets")
    if name in presets and form.get("overwrite") != "1":
        raise HTTPException(409, "已有同名版型")
    presets[name] = _current(session)
    set_setting(session, "deck_layout_presets", presets)
    set_setting(session, "deck_layout_preset", name)
    return _save_and_render(request, session, form)


@router.post("/deck-layout/presets/apply")
async def apply_preset(request: Request, session: Session = Depends(get_session)):
    form = await _form(request)
    name = _preset_name(form)
    presets = get_setting(session, "deck_layout_presets")
    if name not in presets:
        raise HTTPException(404, "沒有這個版型")
    set_setting(session, "deck_layout_preset", name)
    return _save_and_render(request, session, form, presets[name])


@router.post("/deck-layout/presets/delete")
async def delete_preset(request: Request, session: Session = Depends(get_session)):
    form = await _form(request)
    name = _preset_name(form)
    presets = get_setting(session, "deck_layout_presets")
    presets.pop(name, None)
    set_setting(session, "deck_layout_presets", presets)
    if get_setting(session, "deck_layout_preset") == name:
        set_setting(session, "deck_layout_preset", "")
    return _save_and_render(request, session, form)
