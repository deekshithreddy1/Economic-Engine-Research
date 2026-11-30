"""Create a consistent SQLite backup and verify a restore into a temporary file."""
import argparse
import json
import os
from pathlib import Path
import sqlite3
import tempfile
from contextlib import closing


def backup(source,destination):
    source=Path(source).resolve();destination=Path(destination).resolve()
    if not source.is_file(): raise ValueError('Source database does not exist')
    if destination.exists(): raise ValueError('Refusing to overwrite an existing backup')
    destination.parent.mkdir(parents=True,exist_ok=True)
    with closing(sqlite3.connect(source.as_uri()+'?mode=ro',uri=True)) as original, closing(sqlite3.connect(destination)) as saved:
        original.backup(saved)
        if saved.execute('PRAGMA integrity_check').fetchone()[0]!='ok': raise ValueError('Backup integrity check failed')
        with tempfile.TemporaryDirectory(dir=destination.parent) as temp:
            with closing(sqlite3.connect(Path(temp)/'restore.sqlite3')) as restored:
                saved.backup(restored)
                if restored.execute('PRAGMA integrity_check').fetchone()[0]!='ok': raise ValueError('Restore integrity check failed')
                for row in saved.execute("SELECT name FROM sqlite_master WHERE type='table'"):
                    table='"'+row[0].replace('"','""')+'"'
                    if saved.execute('SELECT count(*) FROM '+table).fetchone()!=restored.execute('SELECT count(*) FROM '+table).fetchone():
                        raise ValueError('Restore row counts differ')
    return {'backup':str(destination),'bytes':destination.stat().st_size,'integrity':'ok','restore_test':'passed','encrypted':False}


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--source',default=os.getenv('EIE_DB_PATH',str(Path(__file__).resolve().parents[1]/'data'/'eie.sqlite3')))
    parser.add_argument('--output',required=True)
    args=parser.parse_args()
    print(json.dumps(backup(args.source,args.output),indent=2))
