"""新增全局默认 AI 输出语言配置列与参考图视觉摘要语言列。"""

from alembic import op
import sqlalchemy as sa


revision = "0003_ai_output_language"
down_revision = "0002_gemini_provider_enum"
branch_labels = None
depends_on = None

AI_OUTPUT_LANGUAGE_ENUM = sa.Enum(
    "follow_ui",
    "zh",
    "en",
    name="aioutputlanguage",
    native_enum=False,
)
RESOLVED_OUTPUT_LANGUAGE_ENUM = sa.Enum(
    "zh",
    "en",
    name="resolvedoutputlanguage",
    native_enum=False,
)


def upgrade() -> None:
    with op.batch_alter_table("app_settings") as batch_op:
        batch_op.add_column(
            sa.Column(
                "ai_output_language",
                AI_OUTPUT_LANGUAGE_ENUM,
                nullable=False,
                server_default="follow_ui",
            )
        )
    with op.batch_alter_table("reference_visual_profile") as batch_op:
        batch_op.add_column(
            sa.Column(
                "output_language",
                RESOLVED_OUTPUT_LANGUAGE_ENUM,
                nullable=False,
                server_default="en",
            )
        )


def downgrade() -> None:
    with op.batch_alter_table("reference_visual_profile") as batch_op:
        batch_op.drop_column("output_language")
    with op.batch_alter_table("app_settings") as batch_op:
        batch_op.drop_column("ai_output_language")
