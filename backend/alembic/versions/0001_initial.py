"""初始六表，无数据库外键。此迁移为冻结的结构，不导入运行时模型。"""

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision = "0001"
down_revision = None
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "app_settings",
        sa.Column("key", sa.String(64), primary_key=True),
        sa.Column("value", postgresql.JSONB(), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_table(
        "news_articles",
        sa.Column("id", sa.UUID(), primary_key=True),
        sa.Column("source", sa.String(32), nullable=False),
        sa.Column("source_item_id", sa.Text(), nullable=False),
        sa.Column("canonical_url", sa.Text(), nullable=False),
        sa.Column("title", sa.Text(), nullable=False),
        sa.Column("body_text", sa.Text()),
        sa.Column("raw_payload", postgresql.JSONB(), nullable=False),
        sa.Column("published_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("source_updated_at", sa.DateTime(timezone=True)),
        sa.Column("fetched_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("content_hash", sa.String(64)),
        sa.Column("revision", sa.Integer(), nullable=False),
        sa.Column("content_status", sa.String(24), nullable=False),
        sa.UniqueConstraint("source", "source_item_id", name="uq_article_source_item"),
    )
    op.create_index("ix_articles_published", "news_articles", ["published_at", "id"])
    op.create_table(
        "news_analyses",
        sa.Column("id", sa.UUID(), primary_key=True),
        sa.Column("news_id", sa.UUID(), nullable=False),
        sa.Column("news_revision", sa.Integer(), nullable=False),
        sa.Column("skill_hash", sa.String(64), nullable=False),
        sa.Column("config_hash", sa.String(64), nullable=False),
        sa.Column("model_id", sa.Text(), nullable=False),
        sa.Column("reasoning_effort", sa.String(16), nullable=False),
        sa.Column("result", postgresql.JSONB(), nullable=False),
        sa.Column("usage", postgresql.JSONB(), nullable=False),
        sa.Column("status", sa.String(24), nullable=False),
        sa.Column("is_current", sa.Boolean(), nullable=False),
        sa.Column("generated_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint(
            "news_id", "news_revision", "skill_hash", "config_hash", name="uq_analysis_version"
        ),
    )
    op.create_index(
        "uq_analysis_current",
        "news_analyses",
        ["news_id"],
        unique=True,
        postgresql_where=sa.text("is_current AND status = 'published'"),
    )
    op.create_table(
        "daily_reports",
        sa.Column("id", sa.UUID(), primary_key=True),
        sa.Column("report_date", sa.Date(), nullable=False),
        sa.Column("revision", sa.Integer(), nullable=False),
        sa.Column("input_snapshot", postgresql.JSONB(), nullable=False),
        sa.Column("input_hash", sa.String(64), nullable=False),
        sa.Column("skill_hash", sa.String(64), nullable=False),
        sa.Column("config_hash", sa.String(64), nullable=False),
        sa.Column("model_id", sa.Text(), nullable=False),
        sa.Column("result", postgresql.JSONB(), nullable=False),
        sa.Column("coverage", postgresql.JSONB(), nullable=False),
        sa.Column("usage", postgresql.JSONB(), nullable=False),
        sa.Column("status", sa.String(24), nullable=False),
        sa.Column("is_current", sa.Boolean(), nullable=False),
        sa.Column("generated_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("published_at", sa.DateTime(timezone=True)),
        sa.UniqueConstraint("report_date", "revision", name="uq_report_revision"),
        sa.UniqueConstraint(
            "report_date", "input_hash", "skill_hash", "config_hash", name="uq_report_input"
        ),
    )
    op.create_index(
        "uq_report_current",
        "daily_reports",
        ["report_date"],
        unique=True,
        postgresql_where=sa.text("is_current AND status = 'published'"),
    )
    op.create_table(
        "source_states",
        sa.Column("source", sa.String(32), primary_key=True),
        sa.Column("enabled", sa.Boolean(), nullable=False),
        sa.Column("adapter_ready", sa.Boolean(), nullable=False),
        sa.Column("backfill_start_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("incremental_checkpoint", postgresql.JSONB(), nullable=False),
        sa.Column("backfill_checkpoint", postgresql.JSONB(), nullable=False),
        sa.Column("last_success_at", sa.DateTime(timezone=True)),
        sa.Column("last_error", sa.Text()),
        sa.Column("login_state", sa.String(32), nullable=False),
    )
    op.create_table(
        "jobs",
        sa.Column("id", sa.UUID(), primary_key=True),
        sa.Column("kind", sa.String(40), nullable=False),
        sa.Column("dedupe_key", sa.Text(), nullable=False),
        sa.Column("payload", postgresql.JSONB(), nullable=False),
        sa.Column("progress", postgresql.JSONB(), nullable=False),
        sa.Column("result", postgresql.JSONB(), nullable=False),
        sa.Column("status", sa.String(24), nullable=False),
        sa.Column("priority", sa.Integer(), nullable=False),
        sa.Column("attempts", sa.Integer(), nullable=False),
        sa.Column("max_attempts", sa.Integer(), nullable=False),
        sa.Column("available_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("owner_id", sa.String(64)),
        sa.Column("lease_version", sa.Integer(), nullable=False),
        sa.Column("lease_expires_at", sa.DateTime(timezone=True)),
        sa.Column("heartbeat_at", sa.DateTime(timezone=True)),
        sa.Column("last_error", sa.Text()),
        sa.Column("enqueued_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("completed_at", sa.DateTime(timezone=True)),
        sa.UniqueConstraint("dedupe_key", name="uq_job_dedupe"),
    )
    op.create_index(
        "ix_jobs_claim", "jobs", ["status", "available_at", "priority", "enqueued_at", "id"]
    )
    op.create_index("ix_jobs_lease", "jobs", ["status", "lease_expires_at"])
    # 静态种子 SQL 支持离线输出，不读取应用凭据，不生成虚构业务数据。
    op.execute("""
        INSERT INTO app_settings (key, value, version, updated_at) VALUES
        ('backfill', '{"start_at":"2026-11-01T00:00:00+08:00"}'::jsonb, 1, CURRENT_TIMESTAMP),
        ('public', '{"title":"NewsLens","timezone":"Asia/Shanghai"}'::jsonb, 1, CURRENT_TIMESTAMP)
    """)
    op.execute("""
        INSERT INTO source_states (source, enabled, adapter_ready, backfill_start_at,
          incremental_checkpoint, backfill_checkpoint, login_state)
        SELECT source, true, false, TIMESTAMPTZ '2026-11-01 00:00:00+08:00',
          '{}'::jsonb, '{}'::jsonb,
          CASE WHEN source = 'jin10' THEN 'not_configured' ELSE 'not_required' END
        FROM (VALUES ('wallstreetcn'), ('cls'), ('jin10')) AS sources(source)
    """)


def downgrade() -> None:
    # 仅供明确授权的隔离测试回退；业务库执行会删除数据。
    for name in (
        "jobs",
        "source_states",
        "daily_reports",
        "news_analyses",
        "news_articles",
        "app_settings",
    ):
        op.drop_table(name)
