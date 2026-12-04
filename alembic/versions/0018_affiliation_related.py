"""名稱包含本校校名的其他 Scopus 機構（他校、醫院、本校學院），與每次分析當時要排除的他機構

Revision ID: 0018_affiliation_related
Revises: 0017_api_cache_endpoint_index
Create Date: 2026-12-04 21:00:00
"""
from alembic import op
import sqlalchemy as sa


revision = '0018_affiliation_related'
down_revision = '0017_api_cache_endpoint_index'
branch_labels = None
depends_on = None


def upgrade() -> None:
    # NULL 表示還沒分類過：下次開始分析時會重新查詢這間學校
    op.add_column('school_affiliations', sa.Column('related_json', sa.Text(), nullable=True))
    # NULL 表示舊分析：只用 mapping 中的學校判斷名稱相近的他校
    op.add_column('runs', sa.Column('extra_others_json', sa.Text(), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table('runs') as batch:
        batch.drop_column('extra_others_json')
    with op.batch_alter_table('school_affiliations') as batch:
        batch.drop_column('related_json')
