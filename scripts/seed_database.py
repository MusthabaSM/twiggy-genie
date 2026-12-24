"""Run from the repository with the backend virtual environment."""

import json
import sys
from pathlib import Path


def main() -> int:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))
    try:
        from app.core.config import settings
        from app.db.session import SessionLocal
        from app.services.seed import seed_database

        with SessionLocal() as session:
            result = seed_database(session, settings.resolved_dataset_dir)
        print(json.dumps(result, sort_keys=True))
        return 0
    except Exception as exc:
        print(
            f"Seed failed ({type(exc).__name__}). Check migration, connection and v1 data.",
            file=sys.stderr,
        )
        return 1


if __name__ == "__main__":
    sys.exit(main())
