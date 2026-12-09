from logging.config import fileConfig

from alembic import context
from sqlalchemy import engine_from_config, pool

from crm_core.config import get_settings
from crm_core.db import Base
from crm_core.modules import load_modules

config = context.config
if config.config_file_name is not None:
    fileConfig(config.config_file_name)

settings = get_settings()
config.set_main_option("sqlalchemy.url", settings.database_url.replace("%", "%%"))

# Importing the modules registers every model (core + enabled modules) on Base.metadata.
load_modules(settings.enabled_modules_list)
target_metadata = Base.metadata


def include_object(obj, name, type_, reflected, compare_to):
    # A table that exists in the DB but has no model (e.g. a module that is disabled in this
    # deployment) must NOT be dropped by autogenerate. Drop tables on purpose, by hand.
    return not (type_ == "table" and reflected and compare_to is None)


def run_migrations_offline() -> None:
    context.configure(
        url=config.get_main_option("sqlalchemy.url"),
        target_metadata=target_metadata,
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
        include_object=include_object,
        compare_type=True,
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
            compare_type=True,
        )
        with context.begin_transaction():
            context.run_migrations()


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
