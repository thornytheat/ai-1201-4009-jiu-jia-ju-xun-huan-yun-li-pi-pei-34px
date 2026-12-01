from contextlib import contextmanager
from pathlib import Path
import sqlite3
import json

from .domain import SalvageSnapshot, InputError, RevisionConflict, CollectionEdition, canonical, fingerprint, integer, object_value


class DispatchRegister:
    def __init__(self, path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.connect() as db:
            db.execute('PRAGMA journal_mode=WAL')
            db.executescript('''
                CREATE TABLE IF NOT EXISTS editions (
                    id INTEGER PRIMARY KEY, effective INTEGER NOT NULL,
                    digest TEXT NOT NULL, body TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS activations (
                    cursor INTEGER PRIMARY KEY, at INTEGER NOT NULL,
                    edition INTEGER NOT NULL REFERENCES editions(id), operation TEXT NOT NULL);
                CREATE INDEX IF NOT EXISTS activation_clock ON activations(at, cursor);
                CREATE TABLE IF NOT EXISTS receipts (
                    actor TEXT NOT NULL, request TEXT NOT NULL, cursor INTEGER NOT NULL,
                    body TEXT NOT NULL, PRIMARY KEY(actor, request, cursor));
                CREATE TABLE IF NOT EXISTS conversations (
                    actor TEXT NOT NULL, session TEXT NOT NULL, cursor INTEGER NOT NULL,
                    turn INTEGER NOT NULL, visibility TEXT NOT NULL, anchor TEXT NOT NULL,
                    PRIMARY KEY(actor, session));
            ''')

    @contextmanager
    def connect(self):
        db = sqlite3.connect(self.path, timeout=8)
        db.execute('PRAGMA foreign_keys=ON')
        try:
            with db:
                yield db
        finally:
            db.close()

    @staticmethod
    def latest(db):
        return db.execute('SELECT cursor,at,edition FROM activations ORDER BY cursor DESC LIMIT 1').fetchone()

    @staticmethod
    def _check_head(head, expected, effective):
        actual = head[0] if head else 0
        if actual != expected:
            raise RevisionConflict(f'expected cursor {expected}, current {actual}')
        if head and effective < head[1]:
            raise InputError('activation cannot move back in time')
        return actual + 1

    def _write(self, expected, at, operation, alter):
        integer(expected, 'expected_cursor')
        integer(at, 'effective')
        with self.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            head = self.latest(db)
            cursor = self._check_head(head, expected, at)
            current = self._edition(db, head[2]) if head else None
            generation, digest, data = alter(db, current)
            db.execute('INSERT INTO activations VALUES (?,?,?,?)', (cursor, at, generation, operation))
        return SalvageSnapshot(CollectionEdition(cursor, generation, digest), data)

    @staticmethod
    def _edition(db, version):
        item = db.execute('SELECT id,digest,body,effective FROM editions WHERE id=?', (version,)).fetchone()
        if item is None:
            raise InputError('unknown edition')
        return item[0], item[1], json.loads(item[2]), item[3]

    def publish(self, expected, at, mutate):
        def apply(db, parent):
            data = object_value(mutate(parent[2] if parent else {}), 'edition')
            try:
                digest, body = fingerprint(data), canonical(data)
            except (TypeError, ValueError) as problem:
                raise InputError('edition contains non-JSON values') from problem
            inserted = db.execute('INSERT INTO editions(effective,digest,body) VALUES (?,?,?)', (at, digest, body))
            return inserted.lastrowid, digest, data
        return self._write(expected, at, 'publish', apply)

    def rollback(self, expected, at, target):
        integer(target, 'generation', 1)

        def restore(db, parent):
            generation, digest, data, created = self._edition(db, target)
            if created > at or parent is None:
                raise InputError('edition not yet available')
            return generation, digest, data
        return self._write(expected, at, 'restore', restore)

    def frame(self, as_of):
        with self.connect() as db:
            db.execute('BEGIN')
            active = self.latest(db)
            selection = db.execute('SELECT cursor,edition FROM activations WHERE at<=? ORDER BY at DESC,cursor DESC LIMIT 1',
                                   (as_of,)).fetchone()
            if selection is None:
                return SalvageSnapshot(CollectionEdition(0, 0, fingerprint({})), {}), active[0] if active else 0
            version, digest, data, _ = self._edition(db, selection[1])
            return SalvageSnapshot(CollectionEdition(selection[0], version, digest), data), active[0]

    def status(self):
        with self.connect() as db:
            current = self.latest(db)
        return {'status':'ready', 'cursor':current[0] if current else 0,
                'generation':current[2] if current else 0, 'effective':current[1] if current else None}

    def timeline(self):
        with self.connect() as db:
            return [dict(zip(('cursor','at','generation','operation'), row)) for row in db.execute(
                'SELECT cursor,at,edition,operation FROM activations ORDER BY cursor DESC LIMIT 50')]

    def contextual_hint(self, actor, session, turn, cursor, visibility):
        if not session:
            return ''
        with self.connect() as db:
            row = db.execute('SELECT cursor,turn,visibility,anchor FROM conversations WHERE actor=? AND session=?',
                             (actor, session)).fetchone()
        if row and row[:3] == (cursor, turn - 1, visibility):
            return row[3]
        return ''

    def record(self, actor, request, pickup_revision, reply, conversation=None):
        with self.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            existing = db.execute('SELECT body FROM receipts WHERE actor=? AND request=? AND cursor=?',
                                  (actor, request, pickup_revision.cursor)).fetchone()
            if existing:
                return json.loads(existing[0])
            payload = canonical(reply)
            db.execute('INSERT INTO receipts VALUES (?,?,?,?)', (actor, request, pickup_revision.cursor, payload))
            if conversation:
                latest = self.latest(db)
                if not latest or latest[0] != pickup_revision.cursor:
                    return json.loads(payload)
                session, turn, visibility, anchor = conversation
                db.execute('''INSERT INTO conversations VALUES (?,?,?,?,?,?)
                    ON CONFLICT(actor,session) DO UPDATE SET cursor=excluded.cursor, turn=excluded.turn,
                        visibility=excluded.visibility, anchor=excluded.anchor
                    WHERE (excluded.cursor > conversations.cursor) OR
                          (excluded.cursor = conversations.cursor AND excluded.turn > conversations.turn)''',
                           (actor, session, pickup_revision.cursor, turn, visibility, anchor))
        return json.loads(payload)
