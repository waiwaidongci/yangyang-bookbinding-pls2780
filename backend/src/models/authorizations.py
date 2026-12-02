"""Persistence for lot authorization withdrawals and run/batch usage."""
from uuid import uuid4


WITHDRAWAL_SUMMARY = "id, supplier, lot, reason, withdrawn_by, created_at"


def insert_withdrawal(conn, *, lot, supplier, reason, actor_id):
    return conn.execute(
        f"""INSERT INTO lot_withdrawals(id, supplier, lot, reason, withdrawn_by)
        VALUES (%s, %s, %s, %s, %s)
        ON CONFLICT(lot) DO NOTHING RETURNING {WITHDRAWAL_SUMMARY}""",
        (uuid4(), supplier, lot, reason, actor_id),
    ).fetchone()


def by_lot(conn, lot):
    return conn.execute(
        f"SELECT {WITHDRAWAL_SUMMARY} FROM lot_withdrawals WHERE lot=%s", (lot,),
    ).fetchone()


def by_id(conn, withdrawal_id):
    return conn.execute(
        f"SELECT {WITHDRAWAL_SUMMARY} FROM lot_withdrawals WHERE id=%s", (withdrawal_id,),
    ).fetchone()


def latest(conn, limit, offset):
    return conn.execute(
        f"SELECT {WITHDRAWAL_SUMMARY} FROM lot_withdrawals ORDER BY created_at DESC, id DESC LIMIT %s OFFSET %s",
        (limit, offset),
    ).fetchall()


def withdrawn_lots(conn):
    return {row["lot"] for row in conn.execute("SELECT lot FROM lot_withdrawals")}


def usage_for_lot(conn, lot):
    return conn.execute(
        """SELECT run_id, lot, supplier, role, coupon_count
           FROM run_batch_usage WHERE lot=%s ORDER BY run_id""", (lot,),
    ).fetchall()


def usage_for_run(conn, run_id):
    return conn.execute(
        """SELECT run_id, lot, supplier, role, coupon_count
           FROM run_batch_usage WHERE run_id=%s ORDER BY lot""", (run_id,),
    ).fetchall()


def record_lot_usage(conn, run_id, lot, supplier, role, coupon_count):
    """Upsert a single run/lot usage row (used by purge-time backfill)."""
    conn.execute(
        """INSERT INTO run_batch_usage(run_id, lot, supplier, role, coupon_count)
           VALUES (%s, %s, %s, %s, %s)
           ON CONFLICT(run_id, lot) DO UPDATE SET
               supplier=EXCLUDED.supplier, role=EXCLUDED.role, coupon_count=EXCLUDED.coupon_count""",
        (run_id, lot, supplier, role, max(1, coupon_count)),
    )


def record_usage(conn, run_id, result):
    holdout = set(result["diagnostics"]["holdout_lots"])
    counts = {}
    suppliers = {}
    for record in result["records"]:
        lot = record["lot"]
        counts[lot] = counts.get(lot, 0) + 1
        suppliers[lot] = record.get("supplier")
    rows = [
        (run_id, lot, suppliers.get(lot), "holdout" if lot in holdout else "fit", count)
        for lot, count in sorted(counts.items())
    ]
    with conn.cursor() as cursor:
        cursor.executemany(
            """INSERT INTO run_batch_usage(run_id, lot, supplier, role, coupon_count)
               VALUES (%s, %s, %s, %s, %s)
               ON CONFLICT(run_id, lot) DO UPDATE SET
                   supplier=EXCLUDED.supplier, role=EXCLUDED.role, coupon_count=EXCLUDED.coupon_count""",
            rows,
        )
