"""Local SQLite storage with a 3 GB main-database limit."""
import os
import sqlite3
from contextlib import contextmanager
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
MAX_BYTES = 3_000_000_000


@contextmanager
def connect():
    path = Path(os.environ.get('EIE_DB_PATH', str(ROOT / 'data' / 'eie.sqlite3')))
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path, timeout=30)
    try:
        conn.row_factory = sqlite3.Row
        page_size = conn.execute('PRAGMA page_size').fetchone()[0]
        conn.execute(f'PRAGMA max_page_count={MAX_BYTES // page_size}')
        conn.execute('PRAGMA temp_store=MEMORY')
        with conn:
            yield conn
    finally:
        conn.close()


def initialize():
    with connect() as conn:
        conn.executescript((ROOT / 'schema.sql').read_text(encoding='utf-8'))
