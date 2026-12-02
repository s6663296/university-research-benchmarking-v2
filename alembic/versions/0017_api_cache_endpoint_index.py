"""api_cache.endpoint 索引：設定頁統計參考文獻快取時不必掃過整張快取表

Revision ID: 0017_api_cache_endpoint_index
Revises: 0016_ai_chart_notes
Create Date: 2026-12-02 11:00:00
"""
from alembic import op


revision = '0017_api_cache_endpoint_index'
down_revision = '0016_ai_chart_notes'
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_index('ix_api_cache_endpoint', 'api_cache', ['endpoint'], unique=False, if_not_exists=True)


def downgrade() -> None:
    op.drop_index('ix_api_cache_endpoint', table_name='api_cache')
