"""Concurrency, expiration and compatibility checks on disposable databases."""
import secrets
import sqlite3
import threading
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing

import pytest

from app import accounts
from app.models import database


@pytest.fixture
def db(tmp_path, monkeypatch):
    monkeypatch.setattr(database, "DB_PATH", tmp_path / "site.sqlite")
    database.init_db()
    with closing(database.get_db()) as conn:
        yield conn


def form(code, name="member_one"):
    value = secrets.token_urlsafe(24)
    return dict(invite_code=code, username=name, password=value, confirm_password=value)


def test_single_winner_when_code_claimed_concurrently(db, monkeypatch):
    code = accounts.issue_invitation()
    barrier = threading.Barrier(2, timeout=10)
    real_hash = accounts._password_hash

    def simultaneous(value, salt):
        digest = real_hash(value, salt)
        barrier.wait()
        return digest

    def attempt(name):
        try:
            accounts.register(form(code, name), "admin", secrets.token_hex(32))
            return True
        except accounts.FormError:
            return False

    monkeypatch.setattr(accounts, "_password_hash", simultaneous)
    with ThreadPoolExecutor(max_workers=2) as executor:
        assert sorted(executor.map(attempt, ["first", "second"])) == [False, True]
    for table in ("web_members", "web_member_sessions", "web_invitations"):
        assert db.execute(f"SELECT count(*) FROM {table}").fetchone()[0] == 1
    assert db.execute("SELECT used_by FROM web_invitations").fetchone()[0] is not None
    assert not db.execute("SELECT 1 FROM web_sessions").fetchone()


def test_expired_code_does_not_start_expensive_work(db, monkeypatch):
    code = accounts.issue_invitation()
    with db:
        db.execute("UPDATE web_invitations SET expires=0")
    monkeypatch.setattr(accounts, "_password_hash", lambda *a: pytest.fail("unexpected hash"))
    for candidate in (code, secrets.token_urlsafe(24), ""):
        with pytest.raises(accounts.FormError):
            accounts.register(form(candidate), "admin", secrets.token_hex(32))
    assert accounts.dashboard()["invitations"][0]["status"] == "已过期"
    assert not db.execute("SELECT 1 FROM web_members").fetchone()


def test_revoke_during_hash_prevents_account_and_session(db, monkeypatch):
    code = accounts.issue_invitation()
    invitation = accounts.dashboard()["invitations"][0]

    def revoke(*args):
        accounts.revoke_invitation(invitation["id"])
        return bytes(32)

    monkeypatch.setattr(accounts, "_password_hash", revoke)
    with pytest.raises(accounts.FormError):
        accounts.register(form(code), "admin", secrets.token_hex(32))
    assert not db.execute("SELECT 1 FROM web_members").fetchone()
    assert not db.execute("SELECT 1 FROM web_member_sessions").fetchone()


def test_registration_secrets_not_stored_and_expired_sessions_denied(db):
    code = accounts.issue_invitation()
    fields = form(code)
    sid = secrets.token_hex(32)
    accounts.register(fields, "admin", sid)
    row = db.execute("SELECT * FROM web_members").fetchone()
    assert len(row["salt"]) == 16 and len(row["password_hash"]) == 32
    assert fields["password"].encode() != row["password_hash"]
    assert code.encode() != db.execute("SELECT digest FROM web_invitations").fetchone()[0]
    assert accounts.session_name(sid, "admin", True) == fields["username"]
    assert accounts.session_name(sid, "admin", False) is None
    with db:
        db.execute("UPDATE web_member_sessions SET expires=0")
    assert accounts.session_name(sid, "admin", True) is None


def test_existing_owner_session_survives_upgrade(tmp_path, monkeypatch):
    path = tmp_path / "previous.sqlite"
    monkeypatch.setattr(database, "DB_PATH", path)
    sid = secrets.token_hex(32)
    with closing(sqlite3.connect(path)) as old, old:
        old.execute("CREATE TABLE web_sessions (id TEXT PRIMARY KEY, expires INTEGER NOT NULL)")
        old.execute("INSERT INTO web_sessions VALUES (?, ?)", (sid, 4102444800))
    database.init_db()
    database.init_db()
    assert accounts.session_name(sid, "admin", False) == "admin"
    assert accounts.session_name(sid, "admin", True) is None
