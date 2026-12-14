"""Alembic environment: plain SQL migrations, no ORM models."""

from alembic import context
from sqlalchemy import create_engine, pool

url = context.get_x_argument(as_dictionary=True).get("url") or context.config.get_main_option("sqlalchemy.url")
if not url:
    raise SystemExit("No database URL: run python -m ai_power_social_news_platform.db.setup, or alembic -x url=...")

engine = create_engine(url, poolclass=pool.NullPool)
with engine.connect() as connection:
    context.configure(connection=connection, transaction_per_migration=True)
    with context.begin_transaction():
        context.run_migrations()
