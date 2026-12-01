from contextlib import contextmanager
from pathlib import Path
from time import time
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
                CREATE TABLE IF NOT EXISTS confirmations (
                    actor TEXT NOT NULL, session TEXT NOT NULL, confirmation_id TEXT NOT NULL,
                    cursor INTEGER NOT NULL, turn INTEGER NOT NULL, dimension TEXT NOT NULL,
                    question TEXT NOT NULL, options TEXT NOT NULL, request_body TEXT NOT NULL,
                    status TEXT NOT NULL DEFAULT 'open', chosen TEXT, receipt_id TEXT,
                    created_at INTEGER NOT NULL, updated_at INTEGER NOT NULL,
                    PRIMARY KEY(actor, session, confirmation_id));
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

    def save_confirmation(self, *, actor, session, confirmation_id, cursor, turn, dimension,
                          question, options, request_body, now):
        """持久化一轮确认回执的选项快照；同一回执重复提交时幂等覆盖。"""
        integer(cursor, 'confirmation cursor')
        integer(turn, 'confirmation turn', 0, 100000)
        with self.connect() as db:
            db.execute('''INSERT INTO confirmations
                (actor,session,confirmation_id,cursor,turn,dimension,question,options,
                 request_body,status,created_at,updated_at)
                VALUES (?,?,?,?,?,?,?,?,?,?,?,?)
                ON CONFLICT(actor,session,confirmation_id) DO UPDATE SET
                    cursor=excluded.cursor, turn=excluded.turn, dimension=excluded.dimension,
                    question=excluded.question, options=excluded.options,
                    request_body=excluded.request_body, status='open', updated_at=excluded.updated_at''',
                       (actor, session, confirmation_id, cursor, turn, dimension,
                        canonical(question), canonical(options), request_body,
                        'open', now, now))
        return confirmation_id

    def latest_confirmation(self, actor, session):
        """取该会话最近一轮确认（含选项快照与原始请求），答复时据此复核。"""
        with self.connect() as db:
            row = db.execute('''SELECT actor,session,confirmation_id,cursor,turn,dimension,question,options,
                                       request_body,status,chosen,receipt_id,created_at
                                FROM confirmations WHERE actor=? AND session=?
                                ORDER BY rowid DESC LIMIT 1''',
                             (actor, session)).fetchone()
        if row is None:
            return None
        return {
            'actor': row[0], 'session': row[1], 'confirmation_id': row[2],
            'cursor': row[3], 'turn': row[4], 'dimension': row[5],
            'question': json.loads(row[6]),
            'options': json.loads(row[7]), 'request_body': row[8],
            'status': row[9], 'chosen': row[10], 'receipt_id': row[11],
            'created_at': row[12], 'request': json.loads(row[8]),
        }

    def mark_confirmation(self, actor, session, confirmation_id, status,
                          chosen=None, receipt_id=None, now=None):
        with self.connect() as db:
            db.execute('''UPDATE confirmations SET status=?,
                              chosen=COALESCE(?, chosen),
                              receipt_id=COALESCE(?, receipt_id),
                              updated_at=?
                          WHERE actor=? AND session=? AND confirmation_id=?''',
                       (status, chosen, receipt_id, now if now is not None else int(time()),
                        actor, session, confirmation_id))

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
