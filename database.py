"""SQLite storage for VPS records and bot admins.

The `vps` table is checked on every connection, not only at startup. If the
file was replaced, emptied or damaged, the table is built again and the
query is retried once. So `no such table: vps` cannot stop a command.
"""
import logging
import shutil
import sqlite3
import threading
from datetime import datetime, timedelta, timezone
from pathlib import Path

log = logging.getLogger("goatthebot")

SCHEMA = """
CREATE TABLE IF NOT EXISTS vps (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    owner_id    INTEGER NOT NULL,
    owner_name  TEXT    NOT NULL DEFAULT '',
    label       TEXT    NOT NULL,
    container   TEXT    NOT NULL UNIQUE,
    ssh_user    TEXT    NOT NULL DEFAULT 'root',
    password    TEXT    NOT NULL,
    ram         INTEGER NOT NULL,
    cores       INTEGER NOT NULL,
    disk        INTEGER NOT NULL,
    port        INTEGER NOT NULL UNIQUE,
    ip          TEXT    NOT NULL DEFAULT '',
    backend     TEXT    NOT NULL DEFAULT 'docker',
    sshx_url    TEXT    NOT NULL DEFAULT '',
    status      TEXT    NOT NULL DEFAULT 'creating',
    created_at  TEXT    NOT NULL,
    expires_at  TEXT    NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_vps_owner ON vps(owner_id);

CREATE TABLE IF NOT EXISTS admins (
    user_id  INTEGER PRIMARY KEY,
    added_by INTEGER NOT NULL,
    added_at TEXT    NOT NULL
);

CREATE TABLE IF NOT EXISTS meta (
    k TEXT PRIMARY KEY,
    v TEXT NOT NULL
);
"""

COLUMNS = {
    "owner_id", "owner_name", "label", "container", "ssh_user", "password",
    "ram", "cores", "disk",     "port", "ip", "backend", "sshx_url", "status", "ports",
    "created_at", "expires_at",
}

# Columns added after the first release. Old databases get them here.
MIGRATIONS = {
    "ip": "TEXT NOT NULL DEFAULT ''",
    "backend": "TEXT NOT NULL DEFAULT 'docker'",
    "sshx_url": "TEXT NOT NULL DEFAULT ''",
    "ports": "TEXT NOT NULL DEFAULT ''",
}

# Columns used by every INSERT. If one is missing, the table is rebuilt.
REQUIRED = COLUMNS

TABLES = ("vps", "admins", "meta")


def utcnow():
    return datetime.now(timezone.utc)


def to_iso(moment):
    return moment.astimezone(timezone.utc).isoformat(timespec="seconds")


def from_iso(text):
    return datetime.fromisoformat(text)


def in_days(days):
    return utcnow() + timedelta(days=days)


class Database:
    def __init__(self, path):
        self.path = str(path)
        self._lock = threading.Lock()
        self._init_lock = threading.RLock()
        self._ready = False
        self.last_error = ""
        Path(self.path).parent.mkdir(parents=True, exist_ok=True)
        # Build the schema now, so a bad file is handled at startup.
        self._repair("startup")

    # -------------------------------------------------------------- schema
    def _build(self):
        """Create the tables, add old columns, and check the result."""
        self._ready = False
        conn = sqlite3.connect(self.path, timeout=30)
        cur = conn.cursor()
        try:
            cur.executescript(SCHEMA)
            cur.execute("PRAGMA table_info(vps)")
            have = {row[1] for row in cur.fetchall()}
            for name, spec in MIGRATIONS.items():
                if name not in have:
                    cur.execute("ALTER TABLE vps ADD COLUMN {0} {1}".format(
                        name, spec))
                    have.add(name)
            missing = REQUIRED - have
            if missing:
                # Very old table with a different shape: rebuild it.
                cur.execute("ALTER TABLE vps RENAME TO vps_old")
                conn.commit()
                cur.executescript(SCHEMA)
                for name, spec in MIGRATIONS.items():
                    cur.execute(
                        "ALTER TABLE vps ADD COLUMN {0} {1}".format(name, spec))
                cur.execute("DROP TABLE vps_old")
            conn.commit()
            cur.execute("SELECT COUNT(*) FROM vps")
            cur.fetchone()
            cur.execute("SELECT COUNT(*) FROM admins")
            cur.fetchone()
        finally:
            cur.close()
            conn.close()
        self._ready = True

    def _repair(self, reason=""):
        """Build the schema again. Keep a copy of a file that cannot be used."""
        with self._init_lock:
            self._ready = False
            try:
                self._build()
            except sqlite3.DatabaseError as exc:
                backup = "{0}.broken-{1}".format(
                    self.path, utcnow().strftime("%Y%m%d-%H%M%S"))
                try:
                    shutil.move(self.path, backup)
                except Exception:
                    try:
                        Path(self.path).unlink()
                    except Exception:
                        pass
                self._build()
                self.last_error = (
                    "Recovered from a broken database ({0}). "
                    "Old file: {1}".format(exc, backup))
                log.warning("Database %s was broken: %s. Old file: %s",
                            self.path, exc, backup)
            else:
                if reason and reason != "startup":
                    self.last_error = "Database rebuilt ({0}).".format(reason)
                    log.warning("Database %s rebuilt (%s). "
                                "Existing VPS rows were recreated if the file "
                                "was gone.", self.path, reason)

    @staticmethod
    def _tables_ok(conn):
        try:
            rows = conn.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table'"
                " AND name IN ('vps','admins','meta')").fetchall()
        except sqlite3.Error:
            return False
        return len(rows) == len(TABLES)

    def _connect(self):
        self._ensure()
        conn = sqlite3.connect(self.path, timeout=30)
        conn.row_factory = sqlite3.Row
        return conn

    def _ensure(self):
        if self._ready:
            return
        with self._init_lock:
            if not self._ready:
                self._build()

    def recover(self, reason=""):
        """Public repair hook, used when a query reports a missing table."""
        self._repair(reason or "a table was missing")

    def verify(self):
        """Raise a clear error when the vps table still does not work."""
        self._ensure()
        try:
            with self._cursor() as cur:
                cur.execute("SELECT COUNT(*) FROM vps")
                cur.fetchone()
        except sqlite3.Error as exc:
            raise RuntimeError(
                "The database `{0}` has no usable `vps` table: {1}".format(
                    self.path, exc))
        return True

    # ------------------------------------------------------------ plumbing
    def _cursor(self):
        conn = self._connect()
        if self._tables_ok(conn):
            return _Cursor(self, conn)
        conn.close()
        self.recover("the vps table was missing")
        conn = self._connect()
        if not self._tables_ok(conn):
            conn.close()
            raise RuntimeError(
                "The database `{0}` could not be repaired. Check that the "
                "folder is writable.".format(self.path))
        return _Cursor(self, conn)

    # ------------------------------------------------------------------ vps
    def create_vps(self, owner_id, owner_name, label, container, password,
                   ram, cores, disk, port, status="creating", days=30,
                   ssh_user="root", ip="", backend="docker"):
        now = utcnow()
        with self._lock, self._cursor() as cur:
            cur.execute(
                "INSERT INTO vps (owner_id, owner_name, label, container, ssh_user,"
                " password, ram, cores, disk, port, ip, backend, status,"
                " created_at, expires_at)"
                " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (owner_id, owner_name, label, container, ssh_user, password, ram,
                 cores, disk, port, ip, backend, status, to_iso(now),
                 to_iso(in_days(days))),
            )
            # Read the row on the same connection: a second connection would
            # not see the row before this transaction commits.
            cur.execute("SELECT * FROM vps WHERE id = ?", (cur.lastrowid,))
            row = cur.fetchone()
            return dict(row) if row else None

    def get(self, vps_id):
        with self._cursor() as cur:
            cur.execute("SELECT * FROM vps WHERE id = ?", (vps_id,))
            row = cur.fetchone()
            return dict(row) if row else None

    def find(self, needle):
        """Find one VPS by id, container name or label."""
        needle = str(needle).strip()
        if not needle:
            return None
        if needle.isdigit():
            row = self.get(int(needle))
            if row:
                return row
        with self._cursor() as cur:
            cur.execute("SELECT * FROM vps WHERE container = ? OR label = ?",
                        (needle, needle))
            row = cur.fetchone()
            return dict(row) if row else None

    def vps_of(self, owner_id):
        with self._cursor() as cur:
            cur.execute("SELECT * FROM vps WHERE owner_id = ? ORDER BY id",
                        (owner_id,))
            return [dict(r) for r in cur.fetchall()]

    def all_vps(self):
        with self._cursor() as cur:
            cur.execute("SELECT * FROM vps ORDER BY id")
            return [dict(r) for r in cur.fetchall()]

    def update(self, vps_id, **fields):
        data = {k: v for k, v in fields.items() if k in COLUMNS}
        if not data:
            return self.get(vps_id)
        assigns = ", ".join("{0} = ?".format(k) for k in data)
        with self._lock, self._cursor() as cur:
            cur.execute("UPDATE vps SET {0} WHERE id = ?".format(assigns),
                        list(data.values()) + [vps_id])
        return self.get(vps_id)

    def delete(self, vps_id):
        with self._lock, self._cursor() as cur:
            cur.execute("DELETE FROM vps WHERE id = ?", (vps_id,))

    def used_ports(self):
        with self._cursor() as cur:
            cur.execute("SELECT port FROM vps")
            return {r[0] for r in cur.fetchall()}

    def used_ips(self):
        with self._cursor() as cur:
            cur.execute("SELECT ip FROM vps WHERE ip != ''")
            return {r[0] for r in cur.fetchall()}

    def counts(self):
        with self._cursor() as cur:
            cur.execute("SELECT status, COUNT(*) FROM vps GROUP BY status")
            by_status = {r[0]: r[1] for r in cur.fetchall()}
            cur.execute("SELECT COUNT(*) FROM vps")
            total = cur.fetchone()[0]
            cur.execute("SELECT COUNT(DISTINCT owner_id) FROM vps")
            owners = cur.fetchone()[0]
            cur.execute("SELECT COUNT(*) FROM admins")
            admins = cur.fetchone()[0]
        online = by_status.get("running", 0)
        offline = (by_status.get("stopped", 0) + by_status.get("suspended", 0)
                   + by_status.get("expired", 0))
        return {
            "total": total,
            "owners": owners,
            "admins": admins,
            "online": online,
            "offline": offline,
            "running": online,
            "stopped": by_status.get("stopped", 0),
            "suspended": by_status.get("suspended", 0),
            "expired": by_status.get("expired", 0),
        }

    def expired_vps(self):
        now = to_iso(utcnow())
        with self._cursor() as cur:
            cur.execute(
                "SELECT * FROM vps WHERE expires_at < ?"
                " AND status IN ('running','stopped')", (now,))
            return [dict(r) for r in cur.fetchall()]

    # --------------------------------------------------------------- admins
    def add_admin(self, user_id, added_by):
        with self._lock, self._cursor() as cur:
            cur.execute(
                "INSERT OR REPLACE INTO admins (user_id, added_by, added_at)"
                " VALUES (?,?,?)", (user_id, added_by, to_iso(utcnow())))

    def remove_admin(self, user_id):
        with self._lock, self._cursor() as cur:
            cur.execute("DELETE FROM admins WHERE user_id = ?", (user_id,))
            return cur.rowcount > 0

    def is_admin(self, user_id):
        with self._cursor() as cur:
            cur.execute("SELECT 1 FROM admins WHERE user_id = ?", (user_id,))
            return cur.fetchone() is not None

    def admins(self):
        with self._cursor() as cur:
            cur.execute("SELECT * FROM admins ORDER BY added_at")
            return [dict(r) for r in cur.fetchall()]


class _Cursor:
    """Small context manager that commits and always closes the connection.

    When SQLite reports a missing table or column, the database is rebuilt and
    the same statement runs once more.
    """

    def __init__(self, db, conn):
        self.db = db
        self.conn = conn
        self.cur = conn.cursor()

    def _retry(self, sql, params, exc):
        text = str(exc).lower()
        if "no such table" not in text and "no such column" not in text:
            raise exc
        try:
            self.conn.rollback()
        except sqlite3.Error:
            pass
        try:
            self.conn.close()
        except sqlite3.Error:
            pass
        self.db.recover(str(exc))
        self.conn = self.db._connect()
        self.cur = self.conn.cursor()
        return self.cur.execute(sql, params)

    def execute(self, sql, params=()):
        try:
            return self.cur.execute(sql, params)
        except sqlite3.OperationalError as exc:
            return self._retry(sql, params, exc)

    def executescript(self, script):
        return self.cur.executescript(script)

    def fetchone(self):
        return self.cur.fetchone()

    def fetchall(self):
        return self.cur.fetchall()

    @property
    def lastrowid(self):
        return self.cur.lastrowid

    @property
    def rowcount(self):
        return self.cur.rowcount

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        try:
            if exc_type is None:
                self.conn.commit()
            else:
                self.conn.rollback()
        finally:
            try:
                self.cur.close()
            except sqlite3.Error:
                pass
            self.conn.close()
        return False
