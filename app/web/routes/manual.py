"""說明書：在網頁內直接瀏覽 static/manual.pdf（原稿在 docs/manual/使用說明書.html）。"""

from fastapi import APIRouter, Request

from app.web.deps import render

router = APIRouter()


@router.get("/manual")
def manual_page(request: Request):
    return render(request, "manual.html")
