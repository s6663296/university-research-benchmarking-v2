"""三份匯入資料（對標學校資料表、教師人數統計表、計畫經費統計表）在程式啟動時的處理。

每次啟動都從空白開始：把目前的資料標記為不再使用（資料不刪除，過去的分析仍要用），
首頁再詢問要不要帶入上次的資料。
"""

from datetime import datetime

from sqlalchemy import func, select, update
from sqlalchemy.orm import Session

from app.db.models import FundingImport, MappingVersion, TeacherImport
from app.db.settings_store import get_setting, set_setting

MODELS = (MappingVersion, TeacherImport, FundingImport)


def retire_current_imports(session: Session) -> None:
    now = datetime.now()
    for model in MODELS:
        session.execute(update(model).where(model.retired_at.is_(None)).values(retired_at=now))
    session.commit()
    session.expire_all()  # 已載入的物件要重新讀取才看得到失效時間


def start_fresh(session: Session) -> None:
    """啟動時呼叫：停用目前資料，首頁改為詢問是否帶入。上次按了略過，這次啟動照樣再問。"""
    retire_current_imports(session)
    set_setting(session, "offer_previous_imports", True)


def previous_imports(session: Session) -> dict[type, list]:
    """可以帶入的上次資料：每種資料在目前沒有任何資料時，取最後一次一起被停用的那批。"""
    if not get_setting(session, "offer_previous_imports"):
        return {}
    found = {}
    for model in MODELS:
        if session.scalar(select(func.count()).select_from(model).where(model.retired_at.is_(None))):
            continue
        last = session.scalar(select(func.max(model.retired_at)))
        if last is not None:
            found[model] = list(session.scalars(select(model).where(model.retired_at == last)
                                                .order_by(model.id.desc())))
    return found


def restore_previous_imports(session: Session) -> None:
    for rows in previous_imports(session).values():
        for row in rows:
            row.retired_at = None
    session.commit()
    dismiss_previous_imports(session)


def dismiss_previous_imports(session: Session) -> None:
    set_setting(session, "offer_previous_imports", False)
