"""取消 Jev 自动通过阈值的保守下限，保留合法概率范围。"""
from alembic import op
import sqlalchemy as sa

revision = "0015_jev_threshold_range"
down_revision = "0014_script_review_rules"
branch_labels = None
depends_on = None


def upgrade():
    """SQLite 重建约束，原配置、凭据和时间戳原样保留。"""
    with op.batch_alter_table("jev_config") as batch:
        batch.drop_constraint("ck_jev_pass_threshold", type_="check")
        batch.create_check_constraint("ck_jev_pass_threshold", "pass_threshold >= 0 AND pass_threshold <= 1")


def downgrade():
    """不擅自修改用户阈值；无法满足旧约束时在变更表前拒绝降级。"""
    outside_old_range = op.get_bind().scalar(sa.text(
        "SELECT 1 FROM jev_config WHERE pass_threshold < 0.95 OR pass_threshold > 0.999 LIMIT 1"
    ))
    if outside_old_range:
        raise RuntimeError("Cannot downgrade Jev threshold range: saved configuration is outside 0.95–0.999.")
    with op.batch_alter_table("jev_config") as batch:
        batch.drop_constraint("ck_jev_pass_threshold", type_="check")
        batch.create_check_constraint("ck_jev_pass_threshold", "pass_threshold >= 0.95 AND pass_threshold <= 0.999")
