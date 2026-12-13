"""为 imagegenerationprovider 枚举新增 gemini_generate_content 取值。"""

from alembic import op
import sqlalchemy as sa


revision = "0002_gemini_provider_enum"
down_revision = "0001_initial"
branch_labels = None
depends_on = None

OLD_PROVIDER_ENUM = sa.Enum(
    "comfyui",
    "openai_images_compatible",
    name="imagegenerationprovider",
    native_enum=False,
)
NEW_PROVIDER_ENUM = sa.Enum(
    "comfyui",
    "openai_images_compatible",
    "gemini_generate_content",
    name="imagegenerationprovider",
    native_enum=False,
)
TABLES = (
    "image_generation_tool_preset",
    "reference_generation_run",
    "generation_run",
)


def upgrade() -> None:
    for table in TABLES:
        with op.batch_alter_table(table) as batch_op:
            batch_op.alter_column(
                "provider",
                existing_type=OLD_PROVIDER_ENUM,
                type_=NEW_PROVIDER_ENUM,
                existing_nullable=False,
                nullable=False,
            )


def downgrade() -> None:
    for table in TABLES:
        with op.batch_alter_table(table) as batch_op:
            batch_op.alter_column(
                "provider",
                existing_type=NEW_PROVIDER_ENUM,
                type_=OLD_PROVIDER_ENUM,
                existing_nullable=False,
                nullable=False,
            )
