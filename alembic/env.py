from logging.config import fileConfig

from alembic import context
from sqlalchemy import engine_from_config, pool

from app.core.config import settings
from app.core.db import Base

# Importing the package registers every model on Base.metadata.
import app.models  # noqa: F401
from app.models.views import VFeeStatus  # noqa: F401

config = context.config
# The test suite runs these same migrations against the test database by passing
# its URL in — so the schema under test is the one migrations actually produce,
# not a create_all() lookalike that could drift from them.
config.set_main_option(
    "sqlalchemy.url",
    config.attributes.get("sqlalchemy_url") or settings.database_url,
)

if config.config_file_name is not None:
    fileConfig(config.config_file_name)

target_metadata = Base.metadata

# `v_fee_status` is a SQL view we create by hand in the migration. It is mapped as
# an entity so reporting queries can join it, which also puts it on Base.metadata —
# and autogenerate would then happily emit a CREATE TABLE over the top of the view.
VIEWS = {"v_fee_status"}


def include_object(obj, name, type_, reflected, compare_to):
    return not (type_ == "table" and name in VIEWS)


def run_migrations_offline() -> None:
    context.configure(
        url=settings.database_url,
        target_metadata=target_metadata,
        literal_binds=True,
        include_object=include_object,
        dialect_opts={"paramstyle": "named"},
    )
    with context.begin_transaction():
        context.run_migrations()


def run_migrations_online() -> None:
    connectable = engine_from_config(
        config.get_section(config.config_ini_section, {}),
        prefix="sqlalchemy.",
        poolclass=pool.NullPool,
    )
    with connectable.connect() as connection:
        context.configure(
            connection=connection,
            target_metadata=target_metadata,
            include_object=include_object,
        )
        with context.begin_transaction():
            context.run_migrations()


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
