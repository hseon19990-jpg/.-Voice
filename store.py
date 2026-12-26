import sqlite3
from datetime import datetime, timezone
from pathlib import Path


class Store:
    def __init__(self, path: Path):
        path.parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(path)
        self.db.row_factory = sqlite3.Row
        self.db.executescript('''
          CREATE TABLE IF NOT EXISTS voices (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            name TEXT NOT NULL COLLATE NOCASE UNIQUE,
            provider_id TEXT NOT NULL UNIQUE,
            consent_at TEXT NOT NULL,
            pending_verification INTEGER NOT NULL DEFAULT 0,
            created_at TEXT NOT NULL
          );
          CREATE TABLE IF NOT EXISTS daily_usage (
            day TEXT PRIMARY KEY, characters INTEGER NOT NULL DEFAULT 0
          );
        ''')
        self.db.commit()

    def add_voice(self, name, provider_id, consent_at, pending=False):
        with self.db:
            cur = self.db.execute('INSERT INTO voices (name,provider_id,consent_at,pending_verification,created_at) VALUES (?,?,?,?,?)',
                                  (name,provider_id,consent_at,int(pending),now()))
        return cur.lastrowid

    def count(self):
        return self.db.execute('SELECT COUNT(*) FROM voices').fetchone()[0]

    def get(self, id):
        return self.db.execute('SELECT * FROM voices WHERE id=?', (id,)).fetchone()

    def by_name(self,name):
        return self.db.execute('SELECT * FROM voices WHERE name=?', (name,)).fetchone()

    def by_provider(self,provider_id):
        return self.db.execute('SELECT * FROM voices WHERE provider_id=?', (provider_id,)).fetchone()

    def page(self, page, size=8):
        return self.db.execute('SELECT * FROM voices ORDER BY id LIMIT ? OFFSET ?', (size,page*size)).fetchall()

    def delete(self,id):
        with self.db:
            self.db.execute('DELETE FROM voices WHERE id=?',(id,))

    def daily_used(self):
        row=self.db.execute('SELECT characters FROM daily_usage WHERE day=?',(day(),)).fetchone()
        return row[0] if row else 0

    def reserve(self, characters, limit):
        if characters <= 0:
            return False
        with self.db:
            self.db.execute('INSERT OR IGNORE INTO daily_usage(day,characters) VALUES (?,0)',(day(),))
            cur=self.db.execute('UPDATE daily_usage SET characters=characters+? WHERE day=? AND characters+?<=?',(characters,day(),characters,limit))
            return cur.rowcount == 1

    def close(self):
        self.db.close()


def now():
    return datetime.now(timezone.utc).isoformat()


def day():
    return datetime.now(timezone.utc).date().isoformat()
