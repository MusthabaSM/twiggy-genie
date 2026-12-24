"""Use the shared engine online and a credential-free dialect offline."""

from alembic import context

import app.models  # noqa: F401
from app.db.base import Base


def migrate(connection=None):
    context.configure(
        connection=connection,
        dialect_name="postgresql" if connection is None else None,
        target_metadata=Base.metadata,
        literal_binds=connection is None,
    )
    with context.begin_transaction():
        context.run_migrations()


if context.is_offline_mode():
    migrate()
elif context.config.attributes.get("connection") is not None:
    migrate(context.config.attributes["connection"])
else:
    from app.db.session import engine

    try:
        with engine.connect() as conn:
            migrate(conn)
    except Exception as exc:
        raise RuntimeError(f"Migration failed ({type(exc).__name__})") from None
