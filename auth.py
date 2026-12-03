"""User accounts and sign-in tokens for the web API (stored in the same SQLite database as attendance)."""
import hashlib
import hmac
import re
import secrets
import sqlite3
import time
from datetime import datetime

from core import DB_PATH

ROLES = ("admin", "lecturer")
TOKEN_HOURS = 12
USERNAME_RE = re.compile(r"^[a-z0-9._-]{3,32}$")
MIN_PASSWORD, MAX_PASSWORD = 8, 128


def hash_password(password: str, salt: bytes | None = None) -> str:
    salt = salt or secrets.token_bytes(16)
    digest = hashlib.scrypt(password.encode(), salt=salt, n=2 ** 14, r=8, p=1, dklen=32)
    return f"scrypt${salt.hex()}${digest.hex()}"


def verify_password(password: str, stored: str) -> bool:
    _, salt, _digest = stored.split("$")
    return hmac.compare_digest(hash_password(password, bytes.fromhex(salt)), stored)


_DUMMY_HASH = hash_password(secrets.token_hex(16))   # so unknown usernames take as long as wrong passwords


def _token_hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()    # only hashes are stored, never the tokens


def check_username(username: str) -> str:
    username = username.strip().lower()
    if not USERNAME_RE.match(username):
        raise ValueError("Username must be 3-32 characters: letters, numbers, dot, dash or underscore")
    return username


def check_password(password: str) -> str:
    if not MIN_PASSWORD <= len(password) <= MAX_PASSWORD:
        raise ValueError(f"Password must be {MIN_PASSWORD}-{MAX_PASSWORD} characters")
    return password


class AuthStore:
    def __init__(self, path=DB_PATH):
        self.con = sqlite3.connect(path, check_same_thread=False)
        self.con.execute("PRAGMA foreign_keys = ON")
        self.con.executescript(
            """
            CREATE TABLE IF NOT EXISTS users(
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                username TEXT NOT NULL UNIQUE,
                password TEXT NOT NULL,
                role TEXT NOT NULL CHECK(role IN ('admin','lecturer')),
                created TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS auth_tokens(
                token_hash TEXT PRIMARY KEY,
                user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                expires REAL NOT NULL);
            """
        )
        self.con.commit()

    def close(self) -> None:
        self.con.close()

    @staticmethod
    def _user(r) -> dict | None:
        return dict(id=r[0], username=r[1], role=r[2], created=r[3]) if r else None

    def get(self, uid: int) -> dict | None:
        return self._user(self.con.execute("SELECT id, username, role, created FROM users WHERE id=?", (uid,)).fetchone())

    def by_name(self, username: str) -> dict | None:
        return self._user(self.con.execute("SELECT id, username, role, created FROM users WHERE username=?",
                                           (username.strip().lower(),)).fetchone())

    def users(self) -> list[dict]:
        return [self._user(r) for r in
                self.con.execute("SELECT id, username, role, created FROM users ORDER BY role, username")]

    def count(self) -> int:
        return self.con.execute("SELECT COUNT(*) FROM users").fetchone()[0]

    def admin_count(self) -> int:
        return self.con.execute("SELECT COUNT(*) FROM users WHERE role='admin'").fetchone()[0]

    def create(self, username: str, password: str, role: str) -> dict:
        username, password = check_username(username), check_password(password)
        if role not in ROLES:
            raise ValueError("Role must be admin or lecturer")
        if self.by_name(username):
            raise ValueError("That username already exists")
        cur = self.con.execute("INSERT INTO users(username, password, role, created) VALUES(?,?,?,?)",
                               (username, hash_password(password), role, datetime.now().isoformat(timespec="seconds")))
        self.con.commit()
        return self.get(cur.lastrowid)

    def set_password(self, uid: int, password: str, role: str | None = None) -> None:
        """Change a password (and optionally the role). All of that user's sign-ins are ended."""
        self.con.execute("UPDATE users SET password=?, role=COALESCE(?, role) WHERE id=?",
                         (hash_password(check_password(password)), role, uid))
        self.con.execute("DELETE FROM auth_tokens WHERE user_id=?", (uid,))
        self.con.commit()

    def password_ok(self, uid: int, password: str) -> bool:
        r = self.con.execute("SELECT password FROM users WHERE id=?", (uid,)).fetchone()
        return bool(r) and verify_password(password, r[0])

    def delete(self, uid: int) -> None:
        self.con.execute("DELETE FROM users WHERE id=?", (uid,))
        self.con.commit()

    def issue_token(self, uid: int) -> str:
        token = secrets.token_urlsafe(32)
        self.con.execute("DELETE FROM auth_tokens WHERE expires<?", (time.time(),))
        self.con.execute("INSERT INTO auth_tokens(token_hash, user_id, expires) VALUES(?,?,?)",
                         (_token_hash(token), uid, time.time() + TOKEN_HOURS * 3600))
        self.con.commit()
        return token

    def login(self, username: str, password: str) -> dict | None:
        r = self.con.execute("SELECT id, password FROM users WHERE username=?", (username.strip().lower(),)).fetchone()
        ok = verify_password(password[:MAX_PASSWORD], r[1] if r else _DUMMY_HASH)
        return self.get(r[0]) if r and ok else None

    def user_for(self, token: str) -> dict | None:
        r = self.con.execute(
            "SELECT u.id, u.username, u.role, u.created FROM auth_tokens t JOIN users u ON u.id=t.user_id "
            "WHERE t.token_hash=? AND t.expires>?", (_token_hash(token), time.time())).fetchone()
        return self._user(r)

    def logout(self, token: str) -> None:
        self.con.execute("DELETE FROM auth_tokens WHERE token_hash=?", (_token_hash(token),))
        self.con.commit()
