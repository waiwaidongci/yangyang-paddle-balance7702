"""Queries for handover batches, orders, receipts and the ordered ledger."""
from uuid import uuid4

from psycopg.types.json import Jsonb


ORDER_COLUMNS = (
    "id, batch_run_id, paddle_id, action, state, generation, origin, "
    "supersedes_order_id, pending_action, pending_run_id, created_at, updated_at"
)
BATCH_COLUMNS = (
    "run_id, state, generation, published_generation, current_run_id, "
    "previous_run_id, previous_generation, created_at, updated_at"
)
RECEIPT_COLUMNS = "id, order_id, batch_run_id, paddle_id, action, created_at"


def batch_for_run(conn, run_id, lock=False):
    """Resolve the batch that owns a base or refit run, optionally locking it."""
    statement = (
        f"SELECT b.* FROM handover_batches b JOIN runs r ON r.id=%s "
        f"WHERE b.run_id = COALESCE(r.basis_run_id, r.id)"
    )
    if lock:
        statement += " FOR UPDATE OF b"
    return conn.execute(statement, (run_id,)).fetchone()


def batch(conn, root_id, lock=False):
    statement = f"SELECT {BATCH_COLUMNS} FROM handover_batches WHERE run_id=%s"
    if lock:
        statement += " FOR UPDATE"
    return conn.execute(statement, (root_id,)).fetchone()


def create_batch(conn, root_id, current_run_id):
    return conn.execute(
        f"""INSERT INTO handover_batches(run_id, current_run_id)
        VALUES (%s,%s) ON CONFLICT(run_id) DO NOTHING RETURNING {BATCH_COLUMNS}""",
        (root_id, current_run_id),
    ).fetchone()


def suspend(conn, root_id, generation):
    conn.execute(
        "UPDATE handover_batches SET state='suspended', generation=%s, updated_at=now() WHERE run_id=%s",
        (generation, root_id),
    )


def publish(conn, root_id, previous_run_id, previous_generation, current_run_id, published_generation):
    conn.execute(
        """UPDATE handover_batches SET state='open', previous_run_id=%s,
        previous_generation=%s, current_run_id=%s, published_generation=%s, updated_at=now()
        WHERE run_id=%s""",
        (previous_run_id, previous_generation, current_run_id, published_generation, root_id),
    )


def insert_order(conn, batch_run_id, paddle_id, action, generation, origin,
                 state="issued", supersedes_order_id=None):
    return conn.execute(
        f"""INSERT INTO handover_orders(id,batch_run_id,paddle_id,action,generation,origin,state,
        supersedes_order_id) VALUES (%s,%s,%s,%s,%s,%s,%s,%s) RETURNING {ORDER_COLUMNS}""",
        (uuid4(), batch_run_id, paddle_id, action, generation, origin, state, supersedes_order_id),
    ).fetchone()


def set_order_state(conn, order_id, state):
    return conn.execute(
        f"UPDATE handover_orders SET state=%s, updated_at=now() WHERE id=%s RETURNING {ORDER_COLUMNS}",
        (state, order_id),
    ).fetchone()


def set_pending(conn, order_id, pending_action, pending_run_id):
    return conn.execute(
        f"""UPDATE handover_orders SET pending_action=%s, pending_run_id=%s, updated_at=now()
        WHERE id=%s RETURNING {ORDER_COLUMNS}""",
        (pending_action, pending_run_id, order_id),
    ).fetchone()


def confirm_order(conn, order_id, generation):
    """Re-confirm a retained order against the current judgment without changing its identity."""
    return conn.execute(
        f"""UPDATE handover_orders SET generation=%s, pending_action=NULL, pending_run_id=NULL,
        updated_at=now() WHERE id=%s RETURNING {ORDER_COLUMNS}""",
        (generation, order_id),
    ).fetchone()


def order(conn, order_id, lock=False):
    statement = f"SELECT {ORDER_COLUMNS} FROM handover_orders WHERE id=%s"
    if lock:
        statement += " FOR UPDATE"
    return conn.execute(statement, (order_id,)).fetchone()


def live_order(conn, batch_run_id, paddle_id):
    return conn.execute(
        f"""SELECT {ORDER_COLUMNS} FROM handover_orders
        WHERE batch_run_id=%s AND paddle_id=%s AND state IN ('issued','signed')""",
        (batch_run_id, paddle_id),
    ).fetchone()


def latest_order(conn, batch_run_id, paddle_id):
    return conn.execute(
        f"""SELECT {ORDER_COLUMNS} FROM handover_orders
        WHERE batch_run_id=%s AND paddle_id=%s ORDER BY seq DESC LIMIT 1""",
        (batch_run_id, paddle_id),
    ).fetchone()


def orders_page(conn, batch_run_id, state, limit, offset):
    query = f"SELECT {ORDER_COLUMNS} FROM handover_orders WHERE batch_run_id=%s"
    args = [batch_run_id]
    if state is not None:
        query += " AND state=%s"
        args.append(state)
    query += " ORDER BY seq LIMIT %s OFFSET %s"
    args.extend([limit, offset])
    return conn.execute(query, tuple(args)).fetchall()


def order_counts(conn, batch_run_id):
    rows = conn.execute(
        """SELECT state, action, pending_action, count(*) AS total
        FROM handover_orders WHERE batch_run_id=%s
        GROUP BY state, action, pending_action""",
        (batch_run_id,),
    ).fetchall()
    counts = {"orders": 0, "issued": 0, "signed": 0, "settled": 0, "withdrawn": 0,
              "release": 0, "recheck": 0, "pending": 0}
    for row in rows:
        total = int(row["total"])
        counts["orders"] += total
        counts[row["state"]] = counts.get(row["state"], 0) + total
        counts[row["action"]] = counts.get(row["action"], 0) + total
        if row["pending_action"] is not None:
            counts["pending"] += total
    counts["active"] = counts["issued"] + counts["signed"]
    return counts


def insert_receipt(conn, order_id, batch_run_id, paddle_id, action, actor_id, key):
    return conn.execute(
        f"""INSERT INTO handover_receipts(id,order_id,batch_run_id,paddle_id,action,idempotency_key,actor_id)
        VALUES (%s,%s,%s,%s,%s,%s,%s) RETURNING {RECEIPT_COLUMNS}""",
        (uuid4(), order_id, batch_run_id, paddle_id, action, key, actor_id),
    ).fetchone()


def receipt_by_order(conn, order_id):
    return conn.execute(
        f"SELECT {RECEIPT_COLUMNS} FROM handover_receipts WHERE order_id=%s", (order_id,),
    ).fetchone()


def receipt_by_key(conn, batch_run_id, key):
    return conn.execute(
        f"""SELECT {RECEIPT_COLUMNS} FROM handover_receipts
        WHERE batch_run_id=%s AND idempotency_key=%s""", (batch_run_id, key),
    ).fetchone()


def latest_receipt(conn, batch_run_id, paddle_id):
    return conn.execute(
        f"""SELECT r.id, r.order_id, r.batch_run_id, r.paddle_id, r.action, r.created_at
        FROM handover_receipts r JOIN handover_orders o ON o.id=r.order_id
        WHERE r.batch_run_id=%s AND r.paddle_id=%s ORDER BY o.seq DESC LIMIT 1""",
        (batch_run_id, paddle_id),
    ).fetchone()


def insert_correction(conn, batch_run_id, generation, paddle_id, reason, run_id, actor_id, key):
    return conn.execute(
        """INSERT INTO reference_corrections(id,batch_run_id,generation,paddle_id,reason,run_id,
        actor_id,request_key) VALUES (%s,%s,%s,%s,%s,%s,%s,%s)
        RETURNING id, batch_run_id, generation, paddle_id, reason, run_id, created_at""",
        (uuid4(), batch_run_id, generation, paddle_id, reason, run_id, actor_id, key),
    ).fetchone()


def correction_by_key(conn, batch_run_id, key):
    return conn.execute(
        """SELECT id, batch_run_id, generation, paddle_id, reason, run_id, created_at
        FROM reference_corrections WHERE batch_run_id=%s AND request_key=%s""",
        (batch_run_id, key),
    ).fetchone()


def corrections(conn, batch_run_id):
    return conn.execute(
        """SELECT id, batch_run_id, generation, paddle_id, reason, run_id, created_at
        FROM reference_corrections WHERE batch_run_id=%s ORDER BY generation""",
        (batch_run_id,),
    ).fetchall()


def excluded_ids(conn, batch_run_id):
    return [row["paddle_id"] for row in conn.execute(
        "SELECT paddle_id FROM reference_corrections WHERE batch_run_id=%s ORDER BY generation",
        (batch_run_id,),
    ).fetchall()]


def ledger(conn, batch_run_id, kind, paddle_id=None, order_id=None, run_id=None, details=None, actor_id=None):
    conn.execute(
        """INSERT INTO handover_ledger(batch_run_id,kind,paddle_id,order_id,run_id,details,actor_id)
        VALUES (%s,%s,%s,%s,%s,%s,%s)""",
        (batch_run_id, kind, paddle_id, order_id, run_id, Jsonb(details or {}), actor_id),
    )


def ledger_page(conn, batch_run_id, limit, offset):
    return conn.execute(
        """SELECT seq, kind, paddle_id, order_id, run_id, details, actor_id, created_at
        FROM handover_ledger WHERE batch_run_id=%s ORDER BY seq LIMIT %s OFFSET %s""",
        (batch_run_id, limit, offset),
    ).fetchall()
