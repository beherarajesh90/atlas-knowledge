"""Alembic environment. Migrations run as the schema-owner role, never as the runtime role."""

import os

from alembic import context
from sqlalchemy import create_engine, pool

url = os.environ.get("ATLAS_MIGRATION_DATABASE_URL")
if not url:
    raise RuntimeError("ATLAS_MIGRATION_DATABASE_URL is not set")

target_metadata = None  # Tables are added with explicit migrations; no autogenerate yet.


def run_migrations_offline() -> None:
    context.configure(url=url, target_metadata=target_metadata, literal_binds=True)
    with context.begin_transaction():
        context.run_migrations()


def run_migrations_online() -> None:
    engine = create_engine(url, poolclass=pool.NullPool)
    with engine.connect() as connection:
        # Tests run as a superuser and assume the owner role so objects get the right owner.
        set_role = os.environ.get("ATLAS_MIGRATION_SET_ROLE")
        if set_role:
            connection.exec_driver_sql(f'SET ROLE "{set_role}"')
        context.configure(connection=connection, target_metadata=target_metadata)
        with context.begin_transaction():
            context.run_migrations()
        # SET ROLE above autobegins a transaction that alembic then joins but does not commit.
        connection.commit()


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
