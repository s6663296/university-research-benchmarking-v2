"""放進系所簡報的 AI 圖表分析圖片（瀏覽器轉成 PNG 後上傳）

Revision ID: 0019_ai_chart_images
Revises: 0018_affiliation_related
Create Date: 2026-12-08 10:30:00
"""
from alembic import op
import sqlalchemy as sa


revision = '0019_ai_chart_images'
down_revision = '0018_affiliation_related'
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        'ai_chart_images',
        sa.Column('id', sa.Integer(), primary_key=True),
        sa.Column('run_id', sa.Integer(), sa.ForeignKey('runs.id'), nullable=False),
        sa.Column('key', sa.String(), nullable=False),
        sa.Column('position', sa.Integer(), nullable=False),
        sa.Column('title', sa.String(), nullable=False),
        sa.Column('style', sa.String(), nullable=False),
        sa.Column('png', sa.LargeBinary(), nullable=False),
        sa.Column('note_updated_at', sa.DateTime(), nullable=False),
        sa.Column('created_at', sa.DateTime(), nullable=False),
    )
    op.create_index('ix_ai_chart_images_run_id', 'ai_chart_images', ['run_id'])


def downgrade() -> None:
    op.drop_index('ix_ai_chart_images_run_id', 'ai_chart_images')
    op.drop_table('ai_chart_images')
