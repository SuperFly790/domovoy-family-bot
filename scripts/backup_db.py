from __future__ import annotations

import sqlite3
from datetime import datetime
from pathlib import Path

from app.config import get_settings


def main() -> None:
    settings = get_settings()
    src = Path(settings.database_path)
    if not src.exists():
        raise SystemExit(f"Database not found: {src}")
    backup_dir = src.parent / "backups"
    backup_dir.mkdir(parents=True, exist_ok=True)
    dst = backup_dir / f"family_{datetime.now().strftime('%Y%m%d_%H%M%S')}.db"
    with sqlite3.connect(src) as source, sqlite3.connect(dst) as target:
        source.backup(target)
    print(f"BACKUP_OK={dst}")


if __name__ == "__main__":
    main()
