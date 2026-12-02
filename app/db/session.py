from datetime import date, datetime, time, timedelta
from pathlib import Path

from alembic import command
from alembic.config import Config
from sqlalchemy import Engine, create_engine, delete, event, func, inspect, select, text
from sqlalchemy.orm import Session, sessionmaker

from app.db.models import PERMANENT_ENDPOINTS, REFS_ENDPOINT, ApiCache, Base

ALEMBIC_DIR = Path(__file__).resolve().parents[2] / "alembic"
# 合併 main 時重新編號的 migration：舊版號 → 它原本接在後面的版本。資料庫停在舊版號時先退回，
# 再一路升級（重新編號的 migration 本身可重複執行）。
RENUMBERED = {"0008_run_api_usage": "0007_import_retired_at"}


def make_engine(db_path: Path) -> Engine:
    db_path.parent.mkdir(parents=True, exist_ok=True)
    # timeout：其他連線寫入中時最多等幾秒（預設 5 秒）；分析最後的重算在背景執行緒寫入，全校分析要好幾秒
    engine = create_engine(f"sqlite:///{db_path}", connect_args={"check_same_thread": False, "timeout": 30})

    @event.listens_for(engine, "connect")
    def _pragmas(dbapi_conn, _record):
        cur = dbapi_conn.cursor()
        cur.execute("PRAGMA journal_mode=WAL")
        # WAL 下 NORMAL 不會損毀資料庫，只有斷電時可能少最後幾筆寫入；每次寫入的時間約減半（每個 API 回應都會寫額度與快取）
        cur.execute("PRAGMA synchronous=NORMAL")
        cur.execute("PRAGMA journal_size_limit=67108864")  # 寫回後 WAL 縮到 64 MB 以下，否則停在曾經的最大值
        cur.execute("PRAGMA foreign_keys=ON")
        cur.close()

    return engine


def init_db(engine: Engine) -> None:
    """執行 Alembic migration 到最新版。"""
    cfg = Config()
    cfg.set_main_option("script_location", str(ALEMBIC_DIR))
    with engine.begin() as conn:
        if inspect(conn).has_table("alembic_version"):
            for old, base in RENUMBERED.items():
                conn.execute(text("UPDATE alembic_version SET version_num = :base WHERE version_num = :old"),
                             {"base": base, "old": old})
        cfg.attributes["connection"] = conn
        command.upgrade(cfg, "head")


def make_session_factory(engine: Engine) -> sessionmaker[Session]:
    return sessionmaker(engine, expire_on_commit=False)


def clear_all_data(engine: Engine) -> None:
    """清空所有資料表（含 app_settings，設定因此回到預設值），保留資料表結構與 migration 版本。

    參考文獻快取保留：重建全校要上萬次 Abstract Retrieval，只能用 clear_refs_cache 另外清除。
    """
    with engine.begin() as conn:
        for table in reversed(Base.metadata.sorted_tables):
            stmt = table.delete()
            if table.name == ApiCache.__tablename__:
                stmt = stmt.where(ApiCache.endpoint != REFS_ENDPOINT)
            conn.execute(stmt)
    with engine.connect().execution_options(isolation_level="AUTOCOMMIT") as conn:
        conn.exec_driver_sql("VACUUM")  # 釋放磁碟空間


def purge_expired_cache(engine: Engine, cache_days: int, *, compact: bool = False) -> int:
    """刪除超過有效天數、不會再被讀到的 API 快取（永久快取除外），回傳刪除的筆數。啟動時呼叫。

    有效與否和 ApiCache.get_many_dated 同一個標準：取得日在最近 cache_days 天內。
    之後交給 compact_if_sparse 縮小檔案（全校分析一天可留下數百 MB）；compact：不論可用空間多少都 VACUUM。
    """
    expired_before = datetime.combine(date.today() - timedelta(days=cache_days - 1), time.min)
    with engine.begin() as conn:
        deleted = conn.execute(delete(ApiCache).where(ApiCache.endpoint.not_in(PERMANENT_ENDPOINTS),
                                                      ApiCache.fetched_at < expired_before)).rowcount
    compact_if_sparse(engine, force=compact)
    return deleted


def compact_if_sparse(engine: Engine, *, force: bool = False) -> bool:
    """空頁超過檔案一半（或 force）時 VACUUM 縮小檔案，回傳是否執行。啟動時呼叫，平常只讀兩個 PRAGMA。
    force：migration 清掉資料後（compact_db 標記，例如 0018）。那種情況多半是許多半空的頁，空頁數看不出來。"""
    with engine.connect().execution_options(isolation_level="AUTOCOMMIT") as conn:
        pages = conn.exec_driver_sql("PRAGMA page_count").scalar()
        if not force and conn.exec_driver_sql("PRAGMA freelist_count").scalar() * 2 <= pages:
            return False
        conn.exec_driver_sql("VACUUM")
        conn.exec_driver_sql("PRAGMA wal_checkpoint(TRUNCATE)")  # VACUUM 整份寫進 WAL，寫回後清空
    return True


def refs_cache_stats(session: Session) -> tuple[int, int]:
    """參考文獻快取的（篇數, 位元組數）。"""
    count, size = session.execute(select(func.count(), func.coalesce(func.sum(func.length(ApiCache.response_json)), 0))
                                  .where(ApiCache.endpoint == REFS_ENDPOINT)).one()
    return count, size


def clear_refs_cache(engine: Engine) -> int:
    """只刪除參考文獻快取，回傳刪除的篇數。"""
    with engine.begin() as conn:
        return conn.execute(delete(ApiCache).where(ApiCache.endpoint == REFS_ENDPOINT)).rowcount
