"""持仓编辑快照。仅比较可编辑的数据，报价和 K 线变化不影响编辑。"""
import hashlib
import json
from contextlib import closing

from app.models.database import get_db


class EditConflict(Exception):
    pass


def _read(conn):
    account = dict(conn.execute("SELECT principal, total_asset FROM account WHERE id=1").fetchone())
    positions = [dict(row) for row in conn.execute("""
        SELECT code, name, COALESCE(sector, '') AS sector, quantity, cost_price, latest_price
        FROM positions ORDER BY quantity * latest_price DESC, code
    """)]
    # 同一份持仓在刷新报价后可能重新排序，版本计算按代码排序。
    values = sorted((p["code"], p["name"], p["quantity"], p["cost_price"]) for p in positions)
    encoded = json.dumps([account, values], ensure_ascii=False).encode()
    return {"account": account, "positions": positions, "revision": hashlib.sha256(encoded).hexdigest()}


def snapshot():
    with closing(get_db()) as conn, conn:
        conn.execute("BEGIN")
        return _read(conn)


def _check(snapshot, revision):
    if revision != snapshot["revision"]:
        raise EditConflict
    return {row["code"]: row for row in snapshot["positions"]}


def names_needed(data):
    old = _check(snapshot(), data.revision)
    return [p.code for p in data.positions if p.code not in old and not p.name]


def save(data, names):
    added, updated, removed = [], [], []
    with closing(get_db()) as conn, conn:
        conn.execute("BEGIN IMMEDIATE")
        # 查名期间也可能有其他编辑器完成保存，必须持锁后再次确认。
        old = _check(_read(conn), data.revision)
        for pos in data.positions:
            row = old.pop(pos.code, None)
            if row is None:
                name = pos.name or names.get(pos.code) or pos.code
                conn.execute("""
                    INSERT INTO positions (code, name, sector, quantity, cost_price, updated_at)
                    VALUES (?, ?, '', ?, ?, CURRENT_TIMESTAMP)
                """, (pos.code, name, pos.quantity, pos.cost_price))
                added.append(name)
            else:
                name = row["name"] or pos.name or pos.code
                if (row["quantity"], row["cost_price"], row["name"]) != (pos.quantity, pos.cost_price, name):
                    conn.execute("""
                        UPDATE positions SET name=?, quantity=?, cost_price=?, updated_at=CURRENT_TIMESTAMP
                        WHERE code=?
                    """, (name, pos.quantity, pos.cost_price, pos.code))
                    updated.append(name)
        for code, row in old.items():
            conn.execute("DELETE FROM positions WHERE code=?", (code,))
            removed.append(row["name"] or code)
        if data.account:
            conn.execute("UPDATE account SET principal=?, total_asset=? WHERE id=1",
                         (data.account.principal, data.account.total_asset))
    return added, updated, removed
