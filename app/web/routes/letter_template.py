"""信件範本：寄給各系所的資料包中，Word 信件用的範本。"""

from fastapi import APIRouter, Request, UploadFile
from fastapi.responses import FileResponse, RedirectResponse

from app.reports.package import (MARKERS, LetterTemplateError, letter_preview, letter_template, markers_in,
                                 reset_letter_template, save_letter_template)
from app.web.deps import render

router = APIRouter()


def _render(request: Request, status_code: int = 200, error: str | None = None):
    t = letter_template(request.app.state.settings)
    try:
        found, preview = markers_in(t.path), letter_preview(t.path)
    except Exception:   # 範本壞掉時仍要能進來換掉它
        found, preview = [], []
    status = request.query_params.get("status")
    return render(request, "letter_template.html", status_code=status_code,
                  letter=dict(filename=t.filename, is_default=t.is_default, found=found), markers=MARKERS, preview=preview,
                  saved=status == "saved", reset=status == "reset", error=error)


@router.get("/letter-template")
def letter_template_page(request: Request):
    return _render(request)


@router.post("/letter-template")
async def upload_letter_template(request: Request, file: UploadFile):
    try:
        save_letter_template(request.app.state.settings, file.filename or "", await file.read())
    except LetterTemplateError as e:
        return _render(request, status_code=400, error=str(e))
    return RedirectResponse("/letter-template?status=saved", status_code=303)


@router.post("/letter-template/reset")
def reset_letter(request: Request):
    reset_letter_template(request.app.state.settings)
    return RedirectResponse("/letter-template?status=reset", status_code=303)


@router.get("/letter-template/file")
def download_letter_template(request: Request):
    t = letter_template(request.app.state.settings)
    return FileResponse(t.path, filename=t.filename,
                        media_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document")
