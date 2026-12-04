"""簡報版面編輯：預覽上的單頁編輯片段、框與字級的更新、還原與版型。

版面是全域的（存在設定 deck_layout），套用到所有系所與全院簡報；編輯時看的是目前選取的那份簡報。
"""

from fastapi import APIRouter, Depends, HTTPException, Request
from sqlalchemy.orm import Session

from app.db.settings_store import get_setting
from app.reports.deck_layout import FONT_KINDS, ROLES, SLIDE_W, Layout, clean_layout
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
                ref=ref, boxes=boxes, pages=pages, run_id=run_id, deck=deck, deck_name=name,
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
