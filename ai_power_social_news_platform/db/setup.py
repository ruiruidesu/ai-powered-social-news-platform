"""One-time (and repeatable) database setup.

    python -m ai_power_social_news_platform.db.setup

1. Asks for your PostgreSQL admin login (password typed in the terminal, never echoed).
2. Creates the database (default: newsdesk) if it does not exist.
3. Applies all migrations (Alembic upgrade head).
4. Creates one login per service, each in its own group role:
   newsdesk_api -> news_reviewer, newsdesk_orchestrator -> news_orchestrator,
   newsdesk_collector -> news_collector, newsdesk_writer -> news_verifier + news_writer
   (one process verifies and writes). Passwords are random and rotated on every run.
5. Writes DATABASE_URL_API / _ORCHESTRATOR / _COLLECTOR / _WRITER and REVIEWER_NAME into .env
   (other lines are kept; .env is git-ignored). Nothing secret is printed.

Without typing (Docker, CI):
    --admin-password-env VAR   read the admin password from environment variable VAR
    --passwords-from-env       use DB_PASSWORD_API / _ORCHESTRATOR / _COLLECTOR / _WRITER as the
                               service passwords instead of random ones (docker compose sets them)
    --no-env-file              write nothing (the containers get their URLs from compose)
"""

import argparse
import getpass
import os
import re
import secrets
import sys
from pathlib import Path
from urllib.parse import quote

import psycopg
from psycopg import sql

SERVICES = {
    "DATABASE_URL_API": ("newsdesk_api", ("news_reviewer",)),
    "DATABASE_URL_ORCHESTRATOR": ("newsdesk_orchestrator", ("news_orchestrator",)),
    "DATABASE_URL_COLLECTOR": ("newsdesk_collector", ("news_collector",)),
    # the writer process also runs the studio thread: the video step (Dreamina) and publishing (X)
    "DATABASE_URL_WRITER": ("newsdesk_writer", ("news_verifier", "news_writer", "news_renderer", "news_publisher")),
}
ROOT = Path(__file__).resolve().parents[2]


def conninfo(host: str, port: int, user: str, password: str, db: str) -> str:
    return f"postgresql://{quote(user)}:{quote(password, safe='')}@{host}:{port}/{db}"


def ensure_database(host, port, user, password, name) -> bool:
    with psycopg.connect(conninfo(host, port, user, password, "postgres"), autocommit=True) as conn:
        exists = conn.execute("SELECT 1 FROM pg_database WHERE datname = %s", (name,)).fetchone()
        if not exists:
            conn.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(name)))
        return not exists


def migrate(url: str) -> None:
    from alembic import command
    from alembic.config import Config

    cfg = Config(str(ROOT / "alembic.ini"))
    cfg.set_main_option("script_location", str(ROOT / "ai_power_social_news_platform" / "db" / "migrations"))
    cfg.set_main_option("sqlalchemy.url", url.replace("postgresql://", "postgresql+psycopg://", 1).replace("%", "%%"))
    command.upgrade(cfg, "head")


def password_env(key: str) -> str:
    """DATABASE_URL_API -> DB_PASSWORD_API"""
    return "DB_PASSWORD_" + key.removeprefix("DATABASE_URL_")


def ensure_logins(admin_url: str, db: str, passwords: dict[str, str] | None = None) -> dict[str, tuple[str, str]]:
    created = {}
    with psycopg.connect(admin_url, autocommit=True) as conn:
        for key, (login, groups) in SERVICES.items():
            password = (passwords or {}).get(key) or secrets.token_urlsafe(24)
            exists = conn.execute("SELECT 1 FROM pg_roles WHERE rolname = %s", (login,)).fetchone()
            verb = "ALTER" if exists else "CREATE"
            conn.execute(sql.SQL(verb + " ROLE {} LOGIN PASSWORD {}").format(sql.Identifier(login), sql.Literal(password)))
            for group in groups:
                conn.execute(sql.SQL("GRANT {} TO {}").format(sql.Identifier(group), sql.Identifier(login)))
            conn.execute(sql.SQL("GRANT CONNECT ON DATABASE {} TO {}").format(sql.Identifier(db), sql.Identifier(login)))
            created[key] = (login, password)
    return created


def write_env(path: Path, values: dict[str, str]) -> None:
    lines = path.read_text(encoding="utf-8-sig").splitlines() if path.exists() else []
    keep = [line for line in lines if not re.match(r"\s*(" + "|".join(map(re.escape, values)) + r")\s*=", line)]
    if keep and keep[-1].strip():
        keep.append("")
    keep.append("# Written by python -m ai_power_social_news_platform.db.setup")
    keep += [f"{key}={value}" for key, value in values.items()]
    path.write_text("\n".join(keep) + "\n", encoding="utf-8")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Create or update the newsdesk database and service logins.")
    parser.add_argument("--host", default="localhost")
    parser.add_argument("--port", type=int, default=5432)
    parser.add_argument("--admin-user", default="postgres")
    parser.add_argument("--database", default="newsdesk")
    parser.add_argument("--env-file", type=Path, default=ROOT / ".env")
    parser.add_argument("--reviewer", help="Your name for review records (asked if omitted)")
    parser.add_argument("--admin-password-env", metavar="VAR", help="Read the admin password from this variable")
    parser.add_argument("--passwords-from-env", action="store_true",
                        help="Service passwords from DB_PASSWORD_API/_ORCHESTRATOR/_COLLECTOR/_WRITER")
    parser.add_argument("--no-env-file", action="store_true", help="Do not write the connection settings anywhere")
    args = parser.parse_args(argv)
    if not re.fullmatch(r"[a-z_][a-z0-9_]{0,62}", args.database):
        parser.error("Database name: lower-case letters, digits and _ only.")

    if args.admin_password_env:
        password = os.environ.get(args.admin_password_env, "")
        if not password:
            parser.error(f"{args.admin_password_env} is empty or not set.")
    else:
        password = getpass.getpass(f"PostgreSQL password for {args.admin_user}@{args.host}: ")
    passwords = None
    if args.passwords_from_env:
        passwords = {key: os.environ.get(password_env(key), "") for key in SERVICES}
        missing = [password_env(key) for key, value in passwords.items() if len(value) < 16]
        if missing:
            parser.error(f"Set these to random strings of 16+ characters: {', '.join(missing)}")
    reviewer = args.reviewer or (os.environ.get("REVIEWER_NAME") if args.admin_password_env else None) \
        or input("Your name for review records [Rui]: ").strip() or "Rui"
    try:
        new = ensure_database(args.host, args.port, args.admin_user, password, args.database)
        print(f"Database {args.database}: {'created' if new else 'already exists'}.")
        admin_url = conninfo(args.host, args.port, args.admin_user, password, args.database)
        migrate(admin_url)
        print("Migrations: up to date.")
        logins = ensure_logins(admin_url, args.database, passwords)
    except psycopg.OperationalError as exc:
        print(f"Could not connect to PostgreSQL: {str(exc).splitlines()[0]}", file=sys.stderr)
        return 1
    values = {key: conninfo(args.host, args.port, login, pw, args.database) for key, (login, pw) in logins.items()}
    values["REVIEWER_NAME"] = reviewer
    kind = "set from the environment" if passwords else "rotated"
    print(f"Service logins: {', '.join(login for login, _ in logins.values())} (passwords {kind}).")
    if args.no_env_file:
        print("No settings file written (--no-env-file).")
    else:
        write_env(args.env_file, values)
        print(f"Connection settings written to {args.env_file}. Nothing secret was printed.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
