"""Single-owner sign-in. Only the bot and the local CLI can issue a code."""
import asyncio
import hashlib
import secrets
import time
from argon2 import PasswordHasher
from argon2.exceptions import VerificationError, InvalidHashError

CODE_TTL = 300
SESSION_TTL = 12 * 60 * 60
MAX_ATTEMPTS = 5
HASHER = PasswordHasher()


class Throttled(Exception):
    pass


class OwnerAccess:
    def __init__(self, db, cipher):
        self.db = db
        self.cipher = cipher
        self.lock = asyncio.Lock()
        self.initial_hash = None
        self.revision = 0
        self.telegram_code = None
        db.executescript("""
            CREATE TABLE IF NOT EXISTS login_code (
                id INTEGER PRIMARY KEY, value BLOB, expires INTEGER, attempts INTEGER
            );
            CREATE TABLE IF NOT EXISTS sessions (
                digest BLOB PRIMARY KEY, origin TEXT, expires INTEGER, verified_until INTEGER
            );
            CREATE TABLE IF NOT EXISTS administrator (
                id INTEGER PRIMARY KEY, password_hash TEXT
            );
            CREATE TABLE IF NOT EXISTS failed_logins (attempted INTEGER);
        """)

    def prepare_password(self, *, server=False):
        # A cleared hash after an owner change must stay cleared.
        row = self.db.execute("SELECT password_hash FROM administrator WHERE id=1").fetchone()
        if row is None:
            encoded = None if server else HASHER.hash("password")
            with self.db:
                self.db.execute("INSERT INTO administrator VALUES (1,?)", (encoded,))
            self.initial_hash = encoded
        elif row[0]:
            try:
                HASHER.verify(row[0], "password")
            except (VerificationError, InvalidHashError):
                return
            if server:
                with self.db:
                    self.db.execute("UPDATE administrator SET password_hash=NULL WHERE id=1")
                    self.db.execute("DELETE FROM sessions")
                    self.db.execute("DELETE FROM login_code")
                return
            self.initial_hash = row[0]

    def issue(self, *, telegram=False):
        code = f"{secrets.randbelow(100_000_000):08d}"
        value = self.cipher.encrypt(code.encode())
        with self.db:
            self.db.execute("REPLACE INTO login_code VALUES (1,?,?,?)",
                            (value, int(time.time()) + CODE_TTL, MAX_ATTEMPTS))
        self.telegram_code = value if telegram else None
        return code

    def cancel_delivery(self, value):
        # A separate CLI process may already have replaced the code.
        if value:
            with self.db:
                self.db.execute("DELETE FROM login_code WHERE value=?", (value,))
            if self.telegram_code == value:
                self.telegram_code = None

    def contains_code(self, text):
        row = self.db.execute("SELECT value FROM login_code WHERE expires>? AND attempts>0",
                              (int(time.time()),)).fetchone()
        return bool(row and self.cipher.decrypt(row[0]) in text.encode())

    def exchange(self, code, origin):
        now = int(time.time())
        with self.db:
            # Serialize redemption with code replacement from the local CLI.
            self.db.execute("BEGIN IMMEDIATE")
            row = self.db.execute("SELECT value, expires, attempts FROM login_code WHERE id=1").fetchone()
            if not row or row[1] <= now or row[2] <= 0:
                return None
            if not secrets.compare_digest(self.cipher.decrypt(row[0]), code.encode()):
                self.db.execute("UPDATE login_code SET attempts=attempts-1 WHERE id=1")
                return None
            self.db.execute("DELETE FROM login_code")
            return self._session(origin, now + CODE_TTL)

    def _session(self, origin, verified_until=0):
        now = int(time.time())
        self.db.execute("DELETE FROM sessions WHERE expires<=?", (now,))
        token = secrets.token_urlsafe(32)
        self.db.execute("INSERT INTO sessions VALUES (?,?,?,?)",
                        (self.digest(token), origin, now + SESSION_TTL, verified_until))
        return token

    def _password_hash(self):
        row = self.db.execute("SELECT password_hash FROM administrator WHERE id=1").fetchone()
        return row[0] if row else None

    def initial_password(self):
        return self.initial_hash is not None and self._password_hash() == self.initial_hash

    def has_password(self):
        return bool(self._password_hash())

    def recent_code(self, token):
        return bool(self.db.execute("SELECT 1 FROM sessions WHERE digest=? AND verified_until>?",
                                    (self.digest(token), time.time())).fetchone())

    async def _verify(self, username, password):
        now = int(time.time())
        with self.db:
            self.db.execute("DELETE FROM failed_logins WHERE attempted<=?", (now - 300,))
            if self.db.execute("SELECT count(*) FROM failed_logins").fetchone()[0] >= MAX_ATTEMPTS:
                raise Throttled()
        encoded = self._password_hash()
        if encoded and username == "admin":
            try:
                await asyncio.to_thread(HASHER.verify, encoded, password)
            except (VerificationError, InvalidHashError):
                pass
            else:
                return encoded == self._password_hash()
        with self.db:
            self.db.execute("INSERT INTO failed_logins VALUES (?)", (now,))
        return False

    async def sign_in(self, username, password, origin):
        revision = self.revision
        async with self.lock:
            if not await self._verify(username, password) or revision != self.revision:
                return None
            with self.db:
                self.db.execute("DELETE FROM failed_logins")
                return self._session(origin)

    async def set_password(self, token, origin, current, password):
        async with self.lock:
            if not self.recent_code(token) and not await self._verify("admin", current):
                return None
            encoded = await asyncio.to_thread(HASHER.hash, password)
            if not self.valid(token, origin):
                return None
            with self.db:
                self.db.execute("REPLACE INTO administrator VALUES(1,?)", (encoded,))
                self.initial_hash = encoded if password == "password" else None
                self.db.execute("DELETE FROM failed_logins")
                self.db.execute("DELETE FROM sessions")
                self.db.execute("DELETE FROM login_code")
                self.revision += 1
                return self._session(origin)

    @staticmethod
    def digest(token):
        return hashlib.sha256(token.encode()).digest()

    def valid(self, token, origin):
        if not token or len(token) != 43:
            return False
        return self.valid_session(self.digest(token), origin)

    def valid_session(self, digest, origin):
        return self.db.execute(
            "SELECT 1 FROM sessions WHERE digest=? AND origin=? AND expires>?",
            (digest, origin, int(time.time()))).fetchone() is not None

    def logout(self, token):
        with self.db:
            self.db.execute("DELETE FROM sessions WHERE digest=?", (self.digest(token),))

    def revoke_all(self):
        self.revision += 1
        with self.db:
            self.db.execute("DELETE FROM sessions")
            self.db.execute("DELETE FROM login_code")


if __name__ == "__main__":
    from server import DATA
    from storage import Store
    store = Store(DATA)
    try:
        print("One-time login code (5 min):", store.access.issue())
    finally:
        store.db.close()
