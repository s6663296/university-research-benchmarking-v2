"""run_publications.metrics_json 移除 SciVal 原始回應（raw）

raw 每篇數 KB、占逐篇資料九成以上，計算、說明與匯出都不讀它（2026-12-02 實測本機 96 MB 資料庫中占 62 MB）。
pub_to_json 寫入的 raw 固定在最後一個鍵，前面都是數字或布林，從 `, "raw": ` 切掉補上 } 即可。
VACUUM 不能在 migration 的交易裡執行，改留 compact_db 標記由啟動時執行一次：每篇只縮掉數 KB，
騰出的是許多半空的頁而不是整頁空出來，看 freelist 判斷不到。

Revision ID: 0018_drop_stored_scival_raw
Revises: 0017_api_cache_endpoint_index
Create Date: 2026-12-02 15:00:00
"""
from alembic import op


revision = '0018_drop_stored_scival_raw'
down_revision = '0017_api_cache_endpoint_index'
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""
        INSERT OR REPLACE INTO app_settings (key, value_json)
        SELECT 'compact_db', 'true'
        WHERE EXISTS (SELECT 1 FROM run_publications WHERE instr(metrics_json, ', "raw": ') > 0)
    """)
    op.execute("""
        UPDATE run_publications
        SET metrics_json = substr(metrics_json, 1, instr(metrics_json, ', "raw": ') - 1) || '}'
        WHERE instr(metrics_json, ', "raw": ') > 0
    """)


def downgrade() -> None:
    pass   # 原始回應已刪除，無法復原；舊版程式讀取時本來就不需要 raw
