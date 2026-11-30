"""Reference-paddle correction, whole-batch switch, signing and receipts.

The unit of handover is a batch rooted at the base run whose judgment was first
published. Corrections are cumulative ledger postings that suspend signing and
queue a derived re-fit. A re-fit becomes live only through an approving review,
and the switch is applied to every paddle in one transaction.
"""
from src.database import pool
from src.domain.contract import Parameters
from src.errors import Problem
from src.handover_enums import BatchState, OrderState, PendingAction, RunKind
from src.models import audit, datasets, handover, runs


def judge(report):
    """Per-paddle judgment derived from a published artifact."""
    return {
        record["id"]: ("recheck" if record["review"] else "release")
        for record in report["artifact"]["records"]
    }


def _batch_or_404(conn, run_id, lock=False):
    batch = handover.batch_for_run(conn, run_id, lock=lock)
    if batch is None:
        raise Problem(409, "handover_not_started", "This run has no published handover batch yet.")
    return batch


def _batch_item(conn, batch):
    counts = handover.order_counts(conn, batch["run_id"])
    latest_refit = conn.execute(
        """SELECT id, state FROM runs WHERE basis_run_id=%s AND kind='refit'
        ORDER BY correction_generation DESC LIMIT 1""", (batch["run_id"],),
    ).fetchone()
    outstanding = conn.execute(
        """SELECT count(*) AS c FROM runs WHERE basis_run_id=%s AND kind='refit'
        AND state IN ('queued','running')""", (batch["run_id"],),
    ).fetchone()["c"]
    return {
        "batch_run_id": batch["run_id"],
        "state": batch["state"],
        "generation": batch["generation"],
        "published_generation": batch["published_generation"],
        "current_run_id": batch["current_run_id"],
        "previous_run_id": batch["previous_run_id"],
        "previous_generation": batch["previous_generation"],
        "created_at": batch["created_at"],
        "updated_at": batch["updated_at"],
        "latest_refit_run_id": latest_refit["id"] if latest_refit else None,
        "refit_pending": outstanding > 0,
        "counts": counts,
        "corrections": handover.corrections(conn, batch["run_id"]),
    }


def summary(run_id):
    with pool.connection() as conn:
        batch = _batch_or_404(conn, run_id)
        return _batch_item(conn, batch)


def list_orders(run_id, state, limit, offset):
    with pool.connection() as conn:
        batch = _batch_or_404(conn, run_id)
        rows = handover.orders_page(conn, batch["run_id"], state, limit, offset)
        return {"batch_run_id": batch["run_id"], "published_generation": batch["published_generation"],
                "offset": offset, "items": rows}


def ledger(run_id, limit, offset):
    with pool.connection() as conn:
        batch = _batch_or_404(conn, run_id)
        return {"batch_run_id": batch["run_id"], "offset": offset,
                "items": handover.ledger_page(conn, batch["run_id"], limit, offset)}


def register_correction(run_id, actor_id, data, key):
    """Exclude a deformed reference paddle and queue a cumulative re-fit.

    Registering the correction posts to the ledger and suspends signing of the
    old generation in the same transaction. If it wins the race against a
    concurrent sign, that sign is refused; if the sign won, its receipt stands.
    """
    with pool.connection() as conn:
        batch = _batch_or_404(conn, run_id, lock=True)
        if key is not None:
            existing = handover.correction_by_key(conn, batch["run_id"], key)
            if existing is not None:
                if existing["paddle_id"] != data.paddle_id:
                    raise Problem(409, "request_key_conflict",
                                  "This idempotency key already registered another paddle.")
                return _correction_response(conn, batch, existing, replayed=True)
        root = runs.retrieve(conn, batch["run_id"])
        dataset = datasets.retrieve(conn, root["dataset_id"])
        known = {row["id"] for row in dataset["rows"]}
        if data.paddle_id not in known:
            raise Problem(404, "paddle_missing", "That paddle is not in the batch's observations.")
        already = handover.excluded_ids(conn, batch["run_id"])
        if data.paddle_id in already:
            raise Problem(409, "correction_exists", "That paddle is already excluded from the reference.")
        generation = batch["generation"] + 1
        excluded = sorted([*already, data.paddle_id])
        refit = runs.enqueue_refit(
            conn, root["dataset_id"], Parameters.model_validate(root["parameters"]).model_dump(),
            actor_id, batch["run_id"], generation, excluded,
        )
        correction = handover.insert_correction(
            conn, batch["run_id"], generation, data.paddle_id, data.reason, refit["id"], actor_id, key,
        )
        handover.suspend(conn, batch["run_id"], generation)
        handover.ledger(
            conn, batch["run_id"], "correction.registered", paddle_id=data.paddle_id,
            run_id=refit["id"], actor_id=actor_id,
            details={"generation": generation, "reason": data.reason, "excluded_ids": excluded},
        )
        audit.record(conn, actor_id, "handover.correction", batch["run_id"],
                     {"paddle_id": data.paddle_id, "generation": generation, "run_id": str(refit["id"])})
        batch = handover.batch(conn, batch["run_id"])
        return _correction_response(conn, batch, correction, replayed=False)


def _correction_response(conn, batch, correction, replayed):
    return {
        "correction": correction,
        "batch": _batch_item(conn, batch),
        "run_id": correction["run_id"],
        "excluded_ids": handover.excluded_ids(conn, batch["run_id"]),
        "replayed": replayed,
    }


def _run_generation(run):
    return 0 if run["kind"] == RunKind.BASE else int(run["correction_generation"])


def apply_publication(conn, run):
    """Publish an approved run: create the batch, or switch the whole batch.

    Runs inside the reviewer's transaction, so the review row, the batch switch
    and every order change commit together.
    """
    generation = _run_generation(run)
    existing_batch = handover.batch(conn, run["basis_run_id"] or run["id"], lock=True)
    if run["kind"] == RunKind.BASE:
        if existing_batch is not None:
            raise Problem(409, "handover_exists", "This batch already has a published handover.")
        batch = handover.create_batch(conn, run["id"], run["id"])
        _issue_initial(conn, run, batch)
    else:
        if existing_batch is None:
            raise Problem(409, "handover_not_started", "The batch has no handover to correct.")
        if generation != existing_batch["generation"]:
            raise Problem(409, "stale_result",
                          "A newer correction superseded this result; it cannot be published.")
        _switch(conn, run, existing_batch)


def _issue_initial(conn, run, batch):
    judgments = judge(run["report"])
    for paddle_id, action in judgments.items():
        order = handover.insert_order(conn, batch["run_id"], paddle_id, action, 0, "initial")
        handover.ledger(conn, batch["run_id"], "order.issued", paddle_id=paddle_id,
                        order_id=order["id"], run_id=run["id"], details={"action": action, "origin": "initial"})
    handover.ledger(conn, batch["run_id"], "batch.published", run_id=run["id"],
                    details={"generation": 0, "run_id": str(run["id"]), "orders": len(judgments)})


def _switch(conn, run, batch):
    judgments = judge(run["report"])
    generation = _run_generation(run)
    dispatched = retained = pending = 0
    for paddle_id, action in judgments.items():
        latest = handover.latest_order(conn, batch["run_id"], paddle_id)
        if latest is None:
            _new_order(conn, batch, paddle_id, action, generation, "refit", run, "issued")
            dispatched += 1
            continue
        if latest["state"] == OrderState.ISSUED:
            if latest["action"] == action:
                # Unchanged judgment: keep the original order, do not churn the dispatch.
                handover.confirm_order(conn, latest["id"], generation)
                handover.ledger(conn, batch["run_id"], "order.retained", paddle_id=paddle_id,
                                order_id=latest["id"], run_id=run["id"],
                                details={"action": action, "generation": generation})
                retained += 1
            else:
                handover.set_order_state(conn, latest["id"], OrderState.WITHDRAWN)
                handover.ledger(conn, batch["run_id"], "order.superseded", paddle_id=paddle_id,
                                order_id=latest["id"], run_id=run["id"],
                                details={"action": latest["action"], "generation": latest["generation"]})
                _new_order(conn, batch, paddle_id, action, generation, "refit", run, "issued",
                           supersedes_order_id=latest["id"])
                dispatched += 1
        elif latest["state"] == OrderState.SIGNED:
            if latest["action"] == action:
                # The receipt stands; clear any earlier pending flip that no longer applies.
                handover.confirm_order(conn, latest["id"], generation)
                handover.ledger(conn, batch["run_id"], "order.retained", paddle_id=paddle_id,
                                order_id=latest["id"], run_id=run["id"],
                                details={"action": action, "generation": generation})
                retained += 1
            else:
                wanted = PendingAction.SUPPLEMENT_RECHECK.value if action == "recheck" \
                    else PendingAction.WITHDRAW_RECHECK.value
                previous = latest["pending_action"]
                handover.set_pending(conn, latest["id"], wanted, run["id"])
                handover.ledger(conn, batch["run_id"], "order.pending", paddle_id=paddle_id,
                                order_id=latest["id"], run_id=run["id"],
                                details={"action": action, "was": latest["action"],
                                         "pending": wanted, "previous_pending": previous,
                                         "generation": generation})
                pending += 1
        elif latest["state"] == OrderState.SETTLED:
            # The original order is closed out; any pending flip from an older
            # generation is re-decided from this run's judgment alone.
            if latest["pending_action"] is not None:
                handover.set_pending(conn, latest["id"], None, None)
            if latest["action"] == action:
                handover.confirm_order(conn, latest["id"], generation)
                handover.ledger(conn, batch["run_id"], "order.retained", paddle_id=paddle_id,
                                order_id=latest["id"], run_id=run["id"],
                                details={"action": action, "generation": generation})
                retained += 1
            elif action == "recheck":
                _new_order(conn, batch, paddle_id, "recheck", generation, "supplement", run, "issued",
                           supersedes_order_id=latest["id"])
                dispatched += 1
            else:
                # A completed recheck is no longer required; nothing outstanding to withdraw.
                handover.ledger(conn, batch["run_id"], "order.retained", paddle_id=paddle_id,
                                order_id=latest["id"], run_id=run["id"],
                                details={"action": action, "was": latest["action"],
                                         "generation": generation})
                retained += 1
        else:  # a withdrawal record: the cancel stands unless a recheck is required again
            if action == "recheck":
                _new_order(conn, batch, paddle_id, "recheck", generation, "supplement", run, "issued",
                           supersedes_order_id=latest["id"])
                dispatched += 1
            else:
                handover.ledger(conn, batch["run_id"], "order.retained", paddle_id=paddle_id,
                                order_id=latest["id"], run_id=run["id"],
                                details={"action": action, "withdrawn": True})
                retained += 1
    handover.publish(conn, batch["run_id"], batch["current_run_id"], batch["published_generation"],
                     run["id"], generation)
    handover.ledger(conn, batch["run_id"], "batch.published", run_id=run["id"],
                    details={"generation": generation, "run_id": str(run["id"]),
                             "dispatched": dispatched, "retained": retained,
                             "pending": pending})


def _new_order(conn, batch, paddle_id, action, generation, origin, run, state, supersedes_order_id=None):
    order = handover.insert_order(conn, batch["run_id"], paddle_id, action, generation, origin,
                                  state=state, supersedes_order_id=supersedes_order_id)
    handover.ledger(conn, batch["run_id"], "order.issued", paddle_id=paddle_id,
                    order_id=order["id"], run_id=run["id"],
                    details={"action": action, "origin": origin, "generation": generation})
    return order


def _order_in_batch(conn, batch, order_id):
    order = handover.order(conn, order_id, lock=True)
    if order is None or order["batch_run_id"] != batch["run_id"]:
        raise Problem(404, "order_missing", "That handover order is not in this batch.")
    return order


def sign(run_id, order_id, actor_id, key=""):
    """Record a receipt for one order. Retries replay, never re-dispatch."""
    with pool.connection() as conn:
        batch = _batch_or_404(conn, run_id, lock=True)
        order = _order_in_batch(conn, batch, order_id)
        if key:
            receipt = handover.receipt_by_key(conn, batch["run_id"], key)
            if receipt is not None:
                if receipt["order_id"] != order_id:
                    raise Problem(409, "request_key_conflict",
                                  "This idempotency key already signed another order.")
                return {"receipt": receipt, "order": handover.order(conn, order_id), "replayed": True}
        existing = handover.receipt_by_order(conn, order_id)
        if existing is not None:
            return {"receipt": existing, "order": order, "replayed": True}
        if order["state"] == OrderState.WITHDRAWN:
            raise Problem(409, "order_closed", "This order was superseded or withdrawn.")
        if order["state"] == OrderState.SETTLED:
            raise Problem(409, "order_closed", "This order is already closed.")
        if batch["state"] == BatchState.SUSPENDED:
            raise Problem(409, "signing_paused",
                          "A correction suspended signing; wait for the new judgment.")
        if order["generation"] != batch["published_generation"]:
            raise Problem(409, "order_superseded", "A newer judgment replaced this order.")
        receipt = handover.insert_receipt(
            conn, order_id, batch["run_id"], order["paddle_id"], order["action"], actor_id, key or None,
        )
        handover.set_order_state(conn, order_id, OrderState.SIGNED)
        handover.ledger(conn, batch["run_id"], "order.signed", paddle_id=order["paddle_id"],
                        order_id=order_id, run_id=batch["current_run_id"], actor_id=actor_id,
                        details={"action": order["action"], "generation": order["generation"]})
        audit.record(conn, actor_id, "handover.signed", batch["run_id"],
                     {"order_id": str(order_id), "paddle_id": order["paddle_id"]})
        return {"receipt": receipt, "order": handover.order(conn, order_id), "replayed": False}


def settle(run_id, order_id, actor_id):
    """Close a signed order. A flipped judgment is applied only after this point."""
    with pool.connection() as conn:
        batch = _batch_or_404(conn, run_id, lock=True)
        order = _order_in_batch(conn, batch, order_id)
        if order["state"] == OrderState.SETTLED:
            return {"order": order, "issued": _live(conn, batch, order["paddle_id"]), "replayed": True}
        if order["state"] != OrderState.SIGNED:
            raise Problem(409, "order_not_signed", "Only a signed order can be settled.")
        order = handover.set_order_state(conn, order_id, OrderState.SETTLED)
        handover.ledger(conn, batch["run_id"], "order.settled", paddle_id=order["paddle_id"],
                        order_id=order_id, actor_id=actor_id,
                        details={"action": order["action"], "generation": order["generation"]})
        issued = None
        pending = order["pending_action"]
        if pending is not None:
            if batch["state"] == BatchState.SUSPENDED:
                # A newer judgment is being fitted; keep the pending decision unapplied.
                handover.ledger(conn, batch["run_id"], "order.pending_held", paddle_id=order["paddle_id"],
                                order_id=order_id, actor_id=actor_id,
                                details={"pending": pending, "generation": batch["generation"]})
            else:
                issued = _apply_pending(conn, batch, order, pending, actor_id)
        audit.record(conn, actor_id, "handover.settled", batch["run_id"],
                     {"order_id": str(order_id), "paddle_id": order["paddle_id"]})
        return {"order": handover.order(conn, order_id), "issued": issued, "replayed": False}


def _apply_pending(conn, batch, order, pending, actor_id):
    handover.set_pending(conn, order["id"], None, None)
    supplement = pending == PendingAction.SUPPLEMENT_RECHECK
    state = "issued" if supplement else "withdrawn"
    issued = _new_order(conn, batch, order["paddle_id"], "recheck", batch["published_generation"],
                        "supplement", {"id": order["pending_run_id"]}, state,
                        supersedes_order_id=order["id"])
    kind = "order.supplemented" if supplement else "recheck.withdrawn"
    handover.ledger(conn, batch["run_id"], kind, paddle_id=order["paddle_id"],
                    order_id=issued["id"], run_id=order["pending_run_id"], actor_id=actor_id,
                    details={"action": "recheck", "after_settling": str(order["id"])})
    return issued


def _live(conn, batch, paddle_id):
    return handover.live_order(conn, batch["run_id"], paddle_id)


def paddle_readback(run_id, paddle_id):
    """Return old/new judgments, receipts and the current disposition for a paddle."""
    with pool.connection() as conn:
        batch = _batch_or_404(conn, run_id)
        root = runs.retrieve(conn, batch["run_id"])
        dataset = datasets.retrieve(conn, root["dataset_id"])
        if paddle_id not in {row["id"] for row in dataset["rows"]}:
            raise Problem(404, "paddle_missing", "That paddle is not in the batch's observations.")
        lineage = conn.execute(
            """SELECT id, kind, correction_generation, state, report
            FROM runs WHERE id=%s OR basis_run_id=%s
            ORDER BY correction_generation NULLS FIRST, created_at""",
            (batch["run_id"], batch["run_id"]),
        ).fetchall()
        judgments = []
        for run in lineage:
            entry = {
                "run_id": run["id"], "generation": _run_generation(run), "state": run["state"],
                "action": None,
                "published": run["id"] in (batch["current_run_id"], batch["previous_run_id"]),
                "superseded": run["id"] != batch["current_run_id"]
                              and run["id"] in (batch["current_run_id"], batch["previous_run_id"]),
            }
            if run["report"] is not None:
                entry["action"] = judge(run["report"]).get(paddle_id)
                review = conn.execute(
                    "SELECT verdict FROM reviews WHERE run_id=%s", (run["id"],),
                ).fetchone()
                entry["review_verdict"] = review["verdict"] if review else None
            judgments.append(entry)
        orders = conn.execute(
            "SELECT * FROM handover_orders WHERE batch_run_id=%s AND paddle_id=%s ORDER BY seq",
            (batch["run_id"], paddle_id),
        ).fetchall()
        receipts = conn.execute(
            """SELECT r.id, r.order_id, r.paddle_id, r.action, r.created_at
            FROM handover_receipts r JOIN handover_orders o ON o.id=r.order_id
            WHERE r.batch_run_id=%s AND r.paddle_id=%s ORDER BY o.seq""",
            (batch["run_id"], paddle_id),
        ).fetchall()
        live = handover.live_order(conn, batch["run_id"], paddle_id)
        latest = handover.latest_order(conn, batch["run_id"], paddle_id)
        current = live or latest
        return {
            "paddle_id": paddle_id,
            "batch_run_id": batch["run_id"],
            "batch_state": batch["state"],
            "generation": batch["generation"],
            "published_generation": batch["published_generation"],
            "judgments": judgments,
            "orders": orders,
            "receipts": receipts,
            "disposition": current,
            "live": live,
        }
