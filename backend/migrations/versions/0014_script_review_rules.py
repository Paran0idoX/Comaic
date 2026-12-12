"""全局脚本监督规则覆盖；默认内容继续由文件维护。"""
from alembic import op
import sqlalchemy as sa

revision = "0014_script_review_rules"
down_revision = "0013_jev_config"
branch_labels = None
depends_on = None


def upgrade():
    """只增加覆盖字段，不改动模型配置、已有任务或页面。"""
    op.add_column("app_settings", sa.Column("script_review_rules_json", sa.Text(), nullable=True))


def downgrade():
    with op.batch_alter_table("app_settings") as batch:
        batch.drop_column("script_review_rules_json")
