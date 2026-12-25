"""Member credentials, one-use invitations and session storage for the web app."""
import hashlib
import hmac
import re
import secrets
import threading
import time
import unicodedata
from contextlib import closing
from datetime import datetime
from zoneinfo import ZoneInfo

from app.models.database import get_db

SESSION_TTL = 8 * 3600
INVITE_TTL = 24 * 3600
_HASH_SLOTS = threading.BoundedSemaphore(2)
_SHANGHAI = ZoneInfo("Asia/Shanghai")


class FormError(ValueError):
    """Expected message safe to show in a form."""


class Busy(Exception):
    pass


def normalize_name(value):
    return unicodedata.normalize("NFKC", value).strip()


def _password_hash(value: str, salt: bytes) -> bytes:
    # Bound both concurrent memory use and CPU work in this worker.
    if not _HASH_SLOTS.acquire(blocking=False):
        raise Busy
    try:
        return hashlib.scrypt(value.encode(), salt=salt, n=2**15, r=8, p=3,
                              dklen=32, maxmem=64 * 1024**2)
    finally:
        _HASH_SLOTS.release()


def _invite_digest(code):
    return hashlib.sha256(code.encode()).digest()


def issue_invitation():
    code = secrets.token_urlsafe(24)
    with closing(get_db()) as db, db:
        db.execute("INSERT INTO web_invitations (digest, expires) VALUES (?, ?)",
                   (_invite_digest(code), int(time.time()) + INVITE_TTL))
    return code


def dashboard():
    now = int(time.time())
    with closing(get_db()) as db:
        invitations = [dict(row) for row in db.execute("""
            SELECT i.id, i.expires, m.username AS used_by,
                   CASE WHEN i.used_by IS NOT NULL THEN '已使用'
                        WHEN i.revoked THEN '已撤销'
                        WHEN i.expires <= ? THEN '已过期'
                        ELSE '可使用' END AS status
            FROM web_invitations i LEFT JOIN web_members m ON m.id = i.used_by
            ORDER BY i.id DESC
        """, (now,))]
        members = db.execute("SELECT id, username, disabled FROM web_members ORDER BY id DESC").fetchall()
    for item in invitations:
        item["expires_at"] = datetime.fromtimestamp(item.pop("expires"), _SHANGHAI).strftime("%Y-%m-%d %H:%M")
    return {"invitations": invitations, "members": members}


def revoke_invitation(invite_id):
    with closing(get_db()) as db, db:
        db.execute("UPDATE web_invitations SET revoked=1 WHERE id=? AND used_by IS NULL", (invite_id,))


def set_disabled(member_id, disabled):
    with closing(get_db()) as db, db:
        db.execute("UPDATE web_members SET disabled=? WHERE id=?", (disabled, member_id))
        if disabled:
            db.execute("DELETE FROM web_member_sessions WHERE member_id=?", (member_id,))


def _member_session(db, member_id, sid):
    now = int(time.time())
    db.execute("DELETE FROM web_member_sessions WHERE expires <= ?", (now,))
    db.execute("INSERT INTO web_member_sessions (id, member_id, expires) VALUES (?, ?, ?)",
               (sid, member_id, now + SESSION_TTL))


def register(form, admin_name, sid):
    code = form.get("invite_code", "").strip()
    name = normalize_name(form.get("username", ""))
    value = form.get("password", "")
    invalid = "邀请码无效、已过期或已使用，请联系管理员。"
    if not re.fullmatch(r"[A-Za-z0-9_-]{32}", code):
        raise FormError(invalid)
    signature = _invite_digest(code)
    # Do not spend a password hash or hold a SQLite write lock for an invalid code.
    with closing(get_db()) as db:
        if not db.execute("""SELECT 1 FROM web_invitations WHERE digest=?
                             AND used_by IS NULL AND revoked=0 AND expires>?""",
                          (signature, int(time.time()))).fetchone():
            raise FormError(invalid)

    if not re.fullmatch(r"[A-Za-z0-9_.\-\u3400-\u4dbf\u4e00-\u9fff]{3,32}", name):
        raise FormError("请使用 3–32 个中文、英文字母、数字或 . _ - 作为用户名。")
    unavailable = "该用户名不可用，请更换用户名。"
    if name.casefold() in {"admin", normalize_name(admin_name).casefold()}:
        raise FormError(unavailable)
    if not 12 <= len(value) <= 128 or not value.strip():
        raise FormError("请设置 12–128 个字符的密码。")
    if value != form.get("confirm_password"):
        raise FormError("两次输入的密码不一致。")

    salt = secrets.token_bytes(16)
    hashed = _password_hash(value, salt)
    # The first INSERT starts a write transaction. Recheck the code after acquiring
    # the lock. A lost race rolls back this member and their session as well.
    with closing(get_db()) as db, db:
        member = db.execute("""INSERT INTO web_members (username, salt, password_hash)
                               VALUES (?, ?, ?) ON CONFLICT(username) DO NOTHING""",
                            (name, salt, hashed))
        if not member.rowcount:
            raise FormError(unavailable)
        claimed = db.execute("""UPDATE web_invitations SET used_by=? WHERE digest=?
                                AND used_by IS NULL AND revoked=0 AND expires>?""",
                             (member.lastrowid, signature, int(time.time())))
        if not claimed.rowcount:
            raise FormError(invalid)
        _member_session(db, member.lastrowid, sid)


def login_member(name, value, sid):
    with closing(get_db()) as db:
        user = db.execute("SELECT * FROM web_members WHERE username=? AND disabled=0",
                          (normalize_name(name),)).fetchone()
    if not user or not 12 <= len(value) <= 128:
        return False
    if not hmac.compare_digest(_password_hash(value, user["salt"]), user["password_hash"]):
        return False
    with closing(get_db()) as db, db:
        db.execute("BEGIN IMMEDIATE")
        if not db.execute("SELECT 1 FROM web_members WHERE id=? AND disabled=0", (user["id"],)).fetchone():
            return False
        _member_session(db, user["id"], sid)
    return True


def login_admin(sid):
    now = int(time.time())
    with closing(get_db()) as db, db:
        db.execute("DELETE FROM web_sessions WHERE expires<=?", (now,))
        db.execute("INSERT INTO web_sessions VALUES (?,?)", (sid, now + SESSION_TTL))


def session_name(sid, admin_name, member):
    with closing(get_db()) as db:
        now = int(time.time())
        if not member:
            valid = db.execute("SELECT 1 FROM web_sessions WHERE id=? AND expires>?", (sid, now)).fetchone()
            return admin_name if valid else None
        row = db.execute("""SELECT m.username FROM web_member_sessions s
                            JOIN web_members m ON m.id=s.member_id
                            WHERE s.id=? AND s.expires>? AND m.disabled=0""", (sid, now)).fetchone()
        return row["username"] if row else None


def logout(sid, member):
    with closing(get_db()) as db, db:
        if member:
            db.execute("DELETE FROM web_member_sessions WHERE id=?", (sid,))
        else:
            db.execute("DELETE FROM web_sessions WHERE id=?", (sid,))
