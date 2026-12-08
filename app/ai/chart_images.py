"""AI 圖表分析放進系所簡報：網頁上按「放入簡報」時，瀏覽器把頁面上畫好的圖（SVG）轉成 PNG 上傳，存在資料庫；
產生系所簡報時插在「總結與建議」之後。伺服器端不另裝轉圖套件（系統在校內離線使用）。"""

import base64
from dataclasses import dataclass
from datetime import datetime

from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from app.db.models import AiChartImage, AiChartNote

PNG_MAGIC = b"\x89PNG\r\n\x1a\n"
MAX_IMAGES = 20
MAX_BYTES = 8 * 1024 * 1024          # 單張上限（1280×720 的 2 倍圖通常 100～300 KB）
STYLES = ("line", "bar")


class ImageError(ValueError):
    """上傳的內容不是可用的 PNG（訊息直接顯示給使用者）。"""


@dataclass
class DeckImages:
    count: int
    style: str
    saved_at: datetime
    stale: bool                       # 放入後圖表說明又被修改或重新產生


def decode(data: str) -> bytes:
    """瀏覽器送來的 PNG：base64，可帶 data:image/png;base64, 前綴。"""
    raw = data.split(",", 1)[1] if data.startswith("data:") else data
    try:
        png = base64.b64decode(raw, validate=True)
    except ValueError as e:
        raise ImageError("圖片格式不正確") from e
    if not png.startswith(PNG_MAGIC):
        raise ImageError("圖片不是 PNG")
    if len(png) > MAX_BYTES:
        raise ImageError("圖片太大")
    return png


def save(session: Session, note: AiChartNote, style: str, images: list[tuple[str, bytes]]) -> None:
    """整組取代：(標題, PNG) 依順序存。"""
    if style not in STYLES:
        raise ImageError("不認得的圖表畫法")
    if not images or len(images) > MAX_IMAGES:
        raise ImageError("沒有圖片可以放入" if not images else "圖片太多")
    remove(session, note.run_id, note.key, commit=False)
    now = datetime.now()
    for i, (title, png) in enumerate(images):
        session.add(AiChartImage(run_id=note.run_id, key=note.key, position=i, title=title[:200] or f"圖 {i + 1}",
                                 style=style, png=png, note_updated_at=note.updated_at, created_at=now))
    session.commit()


def remove(session: Session, run_id: int, dept: str, commit: bool = True) -> None:
    session.execute(delete(AiChartImage).where(AiChartImage.run_id == run_id, AiChartImage.key == dept))
    if commit:
        session.commit()


def images(session: Session, run_id: int, dept: str) -> list[AiChartImage]:
    return list(session.scalars(select(AiChartImage).where(AiChartImage.run_id == run_id, AiChartImage.key == dept)
                                .order_by(AiChartImage.position)))


def status(session: Session, note: AiChartNote | None, run_id: int, dept: str) -> DeckImages | None:
    rows = images(session, run_id, dept)
    if not rows:
        return None
    stale = note is None or note.updated_at != rows[0].note_updated_at
    return DeckImages(len(rows), rows[0].style, rows[0].created_at, stale)
