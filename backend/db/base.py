"""ORM 声明基类与跨方言一致的约束命名约定。"""

from sqlalchemy import MetaData
from sqlalchemy.orm import DeclarativeBase


# 固定所有索引/唯一/检查/外键/主键命名规则，确保不同关系型数据库生成的约束名一致，后续 ALTER 可移植。
NAMING_CONVENTION = {
    "ix": "ix_%(column_0_label)s",
    "uq": "uq_%(table_name)s_%(column_0_N_name)s",
    "ck": "ck_%(table_name)s_%(constraint_name)s",
    "fk": "fk_%(table_name)s_%(column_0_N_name)s_%(referred_table_name)s",
    "pk": "pk_%(table_name)s",
}


class Base(DeclarativeBase):
    """所有 ORM 模型的统一基类。"""

    metadata = MetaData(naming_convention=NAMING_CONVENTION)
