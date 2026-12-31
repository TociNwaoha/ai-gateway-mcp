"""SQLite with one connection, short transactions, and a ledger the database itself refuses to rewrite."""

import sqlite3
import time
from contextlib import contextmanager

from . import config

SCHEMA = """
create table if not exists users(
  id integer primary key, email text unique not null, pw text not null,
  status text not null default 'active', created int not null);
create table if not exists sessions(
  hash text primary key, user_id int not null references users, expires int not null);
create table if not exists api_keys(
  id integer primary key, user_id int not null references users, name text not null,
  prefix text not null, hash text unique not null, daily_limit int,
  created int not null, last_used int, revoked int);
create table if not exists requests(
  id text primary key, user_id int not null references users, key_id int, model text not null,
  supplier text not null default '',
  status text not null check(status in ('reserved', 'review', 'settled', 'released')),
  hold int not null, charge int not null default 0, error text, created int not null, finished int);
create index if not exists requests_by_user on requests(user_id, created);
create table if not exists ledger(
  id integer primary key, user_id int not null references users, kind text not null,
  amount int not null, ref text not null, note text not null default '', created int not null,
  unique(kind, ref));
create trigger if not exists ledger_no_update before update on ledger
  begin select raise(abort, 'ledger is append-only'); end;
create trigger if not exists ledger_no_delete before delete on ledger
  begin select raise(abort, 'ledger is append-only'); end;
create table if not exists payments(
  id text primary key, user_id int not null references users, cents int not null,
  status text not null default 'pending', created int not null);
create table if not exists payment_events(id text primary key, created int not null);
create table if not exists media(
  id text primary key, user_id int not null references users, request_id text, kind text not null,
  mime text not null, bytes int not null, created int not null);
create table if not exists jobs(
  id text primary key, user_id int not null references users, request_id text not null,
  state text not null, seconds int not null, ready_at int not null, media_id text);
create table if not exists confirmations(
  job_id text primary key, user_id int not null references users, sentence text not null, created int not null);
"""

_conn: sqlite3.Connection | None = None


def now() -> int:
    return int(time.time())


def day_start() -> int:
    return now() // 86400 * 86400


def db() -> sqlite3.Connection:
    global _conn
    if _conn is None:
        _conn = sqlite3.connect(config.DB_PATH, isolation_level=None, check_same_thread=False, timeout=10)
        _conn.row_factory = sqlite3.Row
        for pragma in ("journal_mode=wal", "foreign_keys=on", "synchronous=full", "secure_delete=on"):
            _conn.execute("pragma " + pragma)
        _conn.executescript(SCHEMA)
    return _conn


def close():
    global _conn
    if _conn is not None:
        _conn.close()
        _conn = None


@contextmanager
def tx():
    """'begin immediate' takes the write lock first, so what we read can't change before we write."""
    c = db()
    c.execute("begin immediate")
    try:
        yield c
    except BaseException:
        c.execute("rollback")
        raise
    c.execute("commit")


def one(sql, *args):
    return db().execute(sql, args).fetchone()


def rows(sql, *args):
    return [dict(r) for r in db().execute(sql, args)]


def run(sql, *args):
    return db().execute(sql, args)
