"""Apply the ACCESSPROOF Vercel PostgreSQL schema using DATABASE_URL."""

import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from accessproof.postgres import PostgresStore, StoreUnavailable, migrate


def main() -> None:
    dsn = os.getenv("DATABASE_URL")
    if not dsn:
        raise SystemExit("Set DATABASE_URL in the migration process environment.")
    try:
        applied = migrate(PostgresStore(dsn))
    except StoreUnavailable:
        raise SystemExit("The database connection or migration failed.") from None
    print("Applied migrations: " + ", ".join(applied) if applied else "Schema already current.")


if __name__ == "__main__":
    main()
