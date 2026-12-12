"""新增独立决策 API 配置，旧数据库保持原有聊天和监督行为。"""

from alembic import op
import sqlalchemy as sa
from backend.models.time import utc_now

revision = "0013_jev_config"
down_revision = "0012_repair_prompt_defaults"
branch_labels = None
depends_on = None


def upgrade():
    """只新增单例配置表；API Key 不从环境或聊天配置复制。"""
    table = op.create_table(
        "jev_config",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("base_url", sa.String(1024), nullable=False),
        sa.Column("model", sa.String(255), nullable=False),
        sa.Column("api_key", sa.Text(), nullable=True),
        sa.Column("script_supervisor_enabled", sa.Boolean(), nullable=False),
        sa.Column("pass_threshold", sa.Float(), nullable=False),
        sa.Column("created_at", sa.String(40), nullable=False),
        sa.Column("updated_at", sa.String(40), nullable=False),
        sa.CheckConstraint("id = 1", name="ck_jev_config_singleton"),
        sa.CheckConstraint("pass_threshold >= 0.95 AND pass_threshold <= 0.999", name="ck_jev_pass_threshold"),
    )
    timestamp = utc_now().isoformat()
    op.bulk_insert(table, [{
        "id": 1, "base_url": "https://api.typesafe.ai", "model": "jev-1.13.0",
        "script_supervisor_enabled": False, "pass_threshold": 0.98,
        "created_at": timestamp, "updated_at": timestamp,
    }])


def downgrade():
    op.drop_table("jev_config")
