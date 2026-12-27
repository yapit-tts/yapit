import os
from logging.config import fileConfig

from alembic import context
from sqlalchemy import engine_from_config, pool
from sqlmodel import SQLModel

# Import all models so SQLModel.metadata is populated
from yapit.gateway import domain_models  # noqa: F401

config = context.config

assert config.config_file_name is not None
# uvicorn reports a failed startup on a logger that exists by now
fileConfig(config.config_file_name, disable_existing_loggers=False)

target_metadata = SQLModel.metadata

# Tables we manage; alembic ignores every other table
MANAGED_TABLES = {table.name for table in target_metadata.sorted_tables}


def include_object(object, name, type_, reflected, compare_to):
    """Only include objects that are part of our models."""
    if type_ == "table":
        return name in MANAGED_TABLES
    return object.table.name in MANAGED_TABLES


def get_url() -> str:
    """Get database URL from environment, converting async driver to sync."""
    url = os.environ.get("DATABASE_URL", "")
    # Alembic needs sync driver - convert asyncpg to psycopg
    return url.replace("postgresql+asyncpg://", "postgresql+psycopg://")


def run_migrations() -> None:
    configuration = config.get_section(config.config_ini_section, {})
    configuration["sqlalchemy.url"] = get_url()

    connectable = engine_from_config(
        configuration,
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


run_migrations()
