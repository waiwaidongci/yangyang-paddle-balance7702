"""End-to-end handover: correction, whole-batch switch, signing, receipts, readback."""
import pytest

from src.database import pool
from src.domain import algorithm
from src.domain.contract import Parameters
from src.enums import Verdict
from src.models import users
from src.schemas.handover import CorrectionInput
from src.schemas.reviews import ReviewInput
from src.schemas.runs import RunInput
from src.services import compute, handover, reviews, runs


pytestmark = pytest.mark.usefixtures("seeded")


def _ids():
    with pool.connection() as conn:
        return (users.by_username(conn, "analyst"), users.by_username(conn, "reviewer"))


def _drain():
    while compute.process_one():
        pass


def _run_dataset(name="paddle-trim-H5.csv"):
    with pool.connection() as conn:
        return conn.execute("SELECT * FROM datasets WHERE name=%s", (name,)).fetchone()


def _base_run(analyst, dataset, key="base"):
    run = runs.submit(RunInput(dataset_id=dataset["id"]), analyst["id"], key)
    _drain()
    return run


def _approve(run_id, reviewer, note="reviewed and approved"):
    return reviews.decide(run_id, reviewer["id"], ReviewInput(verdict=Verdict.APPROVE, note=note))


def _find_flip(dataset, want="any"):
    base = algorithm.evaluate(dataset["rows"], Parameters())
    base_j = {r["id"]: ("recheck" if r["review"] else "release") for r in base["records"]}
    for pid in base_j:
        alt = algorithm.evaluate(dataset["rows"], Parameters(), reference_ids=[pid])
        alt_j = {r["id"]: ("recheck" if r["review"] else "release") for r in alt["records"]}
        flips = {k for k in base_j if base_j[k] != alt_j[k]}
        if not flips:
            continue
        if want == "any":
            return pid, flips
        direction = "release_to_recheck" if want == "supplement" else "recheck_to_release"
        matching = {
            k for k in flips
            if (direction == "release_to_recheck" and base_j[k] == "release" and alt_j[k] == "recheck")
            or (direction == "recheck_to_release" and base_j[k] == "recheck" and alt_j[k] == "release")
        }
        if matching:
            return pid, matching
    raise AssertionError(f"No {want} flip found; fixture assumption broke.")


def test_base_approval_issues_one_order_per_paddle():
    analyst, reviewer = _ids()
    dataset = _run_dataset()
    run = _base_run(analyst, dataset)
    _approve(run["id"], reviewer)
    batch = handover.summary(run["id"])
    assert batch["state"] == "open"
    assert batch["published_generation"] == 0
    assert batch["counts"]["orders"] == dataset["row_count"]
    assert batch["counts"]["issued"] == dataset["row_count"]
    assert batch["counts"]["release"] + batch["counts"]["recheck"] == dataset["row_count"]


def test_correction_suspends_signing_and_blocks_stale_publish():
    analyst, reviewer = _ids()
    dataset = _run_dataset()
    run = _base_run(analyst, dataset)
    _approve(run["id"], reviewer)
    orders = handover.list_orders(run["id"], "issued", 50, 0)["items"]
    target_order = orders[0]

    first = handover.register_correction(
        run["id"], reviewer["id"], CorrectionInput(paddle_id=target_order["paddle_id"], reason="bent ref"), "c1")
    assert first["correction"]["generation"] == 1
    batch = handover.summary(run["id"])
    assert batch["state"] == "suspended"
    assert batch["generation"] == 1

    # Signing an old-generation order is refused while suspended.
    from src.errors import Problem
    with pytest.raises(Problem) as error:
        handover.sign(run["id"], target_order["id"], reviewer["id"], "sign-during-suspend")
    assert error.value.code == "signing_paused"

    # A second correction accumulates and creates generation 2.
    second = handover.register_correction(
        run["id"], reviewer["id"], CorrectionInput(paddle_id=orders[1]["paddle_id"], reason="another bent ref"), "c2")
    assert second["correction"]["generation"] == 2
    assert set(second["excluded_ids"]) == {target_order["paddle_id"], orders[1]["paddle_id"]}

    _drain()
    # Generation 1 is stale; posting it must fail.
    with pytest.raises(Problem) as stale:
        _approve(first["run_id"], reviewer)
    assert stale.value.code == "stale_result"

    _approve(second["run_id"], reviewer)
    published = handover.summary(run["id"])
    assert published["state"] == "open"
    assert published["published_generation"] == 2
    assert published["current_run_id"] == second["run_id"]


def test_signed_flip_waits_for_settlement_then_supplements():
    analyst, reviewer = _ids()
    dataset = _run_dataset()
    run = _base_run(analyst, dataset)
    _approve(run["id"], reviewer)
    paddle, flipped = _find_flip(dataset, want="supplement")
    flipped_paddle = sorted(flipped)[0]

    # Sign — but do not settle — the flipped paddle's original release order.
    with pool.connection() as conn:
        base_order = conn.execute(
            "SELECT * FROM handover_orders WHERE batch_run_id=%s AND paddle_id=%s",
            (run["id"], flipped_paddle), ).fetchone()
    assert base_order["action"] == "release"
    handover.sign(run["id"], base_order["id"], reviewer["id"], "pre-sign")

    handover.register_correction(
        run["id"], reviewer["id"], CorrectionInput(paddle_id=paddle, reason="deformed reference"), "c-flip")
    _drain()
    refit = handover.summary(run["id"])["latest_refit_run_id"]
    _approve(refit, reviewer)

    with pool.connection() as conn:
        latest = conn.execute(
            "SELECT * FROM handover_orders WHERE batch_run_id=%s AND paddle_id=%s ORDER BY seq DESC",
            (run["id"], flipped_paddle), ).fetchone()
    # The receipt stands, and the flipped judgment is held, not dispatched.
    assert latest["id"] == base_order["id"]
    assert latest["state"] == "signed"
    assert latest["pending_action"] == "supplement_recheck"

    result = handover.settle(run["id"], latest["id"], reviewer["id"])
    assert result["issued"] is not None
    assert result["issued"]["action"] == "recheck"
    assert result["issued"]["state"] == "issued"
    with pool.connection() as conn:
        live = conn.execute(
            "SELECT count(*) AS c FROM handover_orders WHERE batch_run_id=%s AND paddle_id=%s "
            "AND state IN ('issued','signed')", (run["id"], flipped_paddle)).fetchone()["c"]
    assert live == 1


def test_signed_recheck_flip_is_withdrawn_after_settlement():
    analyst, reviewer = _ids()
    dataset = _run_dataset()
    run = _base_run(analyst, dataset)
    _approve(run["id"], reviewer)
    paddle, flipped = _find_flip(dataset, want="withdraw")
    flipped_paddle = sorted(flipped)[0]

    with pool.connection() as conn:
        base_order = conn.execute(
            "SELECT * FROM handover_orders WHERE batch_run_id=%s AND paddle_id=%s",
            (run["id"], flipped_paddle), ).fetchone()
    assert base_order["action"] == "recheck"
    handover.sign(run["id"], base_order["id"], reviewer["id"], "pre-sign-recheck")

    handover.register_correction(
        run["id"], reviewer["id"], CorrectionInput(paddle_id=paddle, reason="deformed reference"), "c-withdraw")
    _drain()
    refit = handover.summary(run["id"])["latest_refit_run_id"]
    _approve(refit, reviewer)

    with pool.connection() as conn:
        latest = conn.execute(
            "SELECT * FROM handover_orders WHERE batch_run_id=%s AND paddle_id=%s ORDER BY seq DESC",
            (run["id"], flipped_paddle), ).fetchone()
    assert latest["state"] == "signed"
    assert latest["pending_action"] == "withdraw_recheck"

    result = handover.settle(run["id"], latest["id"], reviewer["id"])
    assert result["issued"] is not None
    assert result["issued"]["action"] == "recheck"
    assert result["issued"]["state"] == "withdrawn"
    with pool.connection() as conn:
        live = conn.execute(
            "SELECT count(*) AS c FROM handover_orders WHERE batch_run_id=%s AND paddle_id=%s "
            "AND state IN ('issued','signed')", (run["id"], flipped_paddle)).fetchone()["c"]
    assert live == 0


def test_readback_shows_old_new_and_current_disposition():
    analyst, reviewer = _ids()
    dataset = _run_dataset()
    run = _base_run(analyst, dataset)
    _approve(run["id"], reviewer)
    orders = handover.list_orders(run["id"], "issued", 1, 0)["items"]
    paddle = orders[0]["paddle_id"]
    handover.register_correction(
        run["id"], reviewer["id"], CorrectionInput(paddle_id=paddle, reason="deformed ref"), "c1")
    _drain()
    refit = handover.summary(run["id"])["latest_refit_run_id"]
    _approve(refit, reviewer)

    view = handover.paddle_readback(run["id"], paddle)
    generations = {entry["generation"]: entry for entry in view["judgments"]}
    assert 0 in generations and 1 in generations
    assert generations[0]["published"] is True
    assert generations[1]["published"] is True
    assert generations[0]["superseded"] is True
    assert view["disposition"] is not None
    assert view["disposition"]["generation"] == 1


def test_receipt_retry_does_not_dispatch_twice():
    analyst, reviewer = _ids()
    dataset = _run_dataset()
    run = _base_run(analyst, dataset)
    _approve(run["id"], reviewer)
    order = handover.list_orders(run["id"], "issued", 1, 0)["items"][0]

    first = handover.sign(run["id"], order["id"], reviewer["id"], "retry-key")
    second = handover.sign(run["id"], order["id"], reviewer["id"], "retry-key")
    assert first["replayed"] is False
    assert second["replayed"] is True
    assert first["receipt"]["id"] == second["receipt"]["id"]

    with pool.connection() as conn:
        count = conn.execute(
            "SELECT count(*) AS c FROM handover_receipts WHERE order_id=%s", (order["id"],)
        ).fetchone()["c"]
        live = conn.execute(
            "SELECT count(*) AS c FROM handover_orders WHERE batch_run_id=%s AND paddle_id=%s "
            "AND state IN ('issued','signed')", (run["id"], order["paddle_id"])).fetchone()["c"]
    assert count == 1
    assert live == 1


def _all_ledger(run_id):
    items, offset = [], 0
    while True:
        page = handover.ledger(run_id, 100, offset)["items"]
        items.extend(page)
        if len(page) < 100:
            return items
        offset += 100


def test_unchanged_orders_survive_switch_and_stay_signable():
    analyst, reviewer = _ids()
    dataset = _run_dataset()
    run = _base_run(analyst, dataset)
    _approve(run["id"], reviewer)
    before = {o["paddle_id"]: o for o in handover.list_orders(run["id"], "issued", 100, 0)["items"]}

    # Corrections only re-decide; without a flip, every order keeps its identity.
    order = next(iter(before.values()))
    handover.sign(run["id"], order["id"], reviewer["id"], "signed-before")
    handover.register_correction(
        run["id"], reviewer["id"], CorrectionInput(paddle_id=order["paddle_id"], reason="deformed ref"), "c1")
    _drain()
    refit = handover.summary(run["id"])["latest_refit_run_id"]
    _approve(refit, reviewer)

    after = {o["paddle_id"]: o for o in handover.list_orders(run["id"], "issued", 100, 0)["items"]}
    # Unchanged issued orders survive with their original ids, now stamped generation 1.
    for paddle_id, original in before.items():
        if original["state"] == "issued" and paddle_id in after:
            assert after[paddle_id]["id"] == original["id"]
            assert after[paddle_id]["generation"] == 1
            handover.sign(run["id"], after[paddle_id]["id"], reviewer["id"], f"sign-{paddle_id}")
    # The pre-signed order still has exactly one receipt and no pending flip.
    with pool.connection() as conn:
        receipt_count = conn.execute(
            "SELECT count(*) AS c FROM handover_receipts WHERE order_id=%s", (order["id"],)
        ).fetchone()["c"]
        stored = conn.execute(
            "SELECT state, pending_action FROM handover_orders WHERE id=%s", (order["id"],)
        ).fetchone()
    assert receipt_count == 1
    assert stored["state"] == "signed"
    assert stored["pending_action"] is None


def test_stale_publication_is_refused_batch_live_is_served():
    from src.services import exports
    from src.errors import Problem

    analyst, reviewer = _ids()
    dataset = _run_dataset()
    run = _base_run(analyst, dataset)
    _approve(run["id"], reviewer)
    before = exports.publication(run["id"])
    assert before["batch"]["generation"] == 0

    order = handover.list_orders(run["id"], "issued", 1, 0)["items"][0]
    handover.register_correction(
        run["id"], reviewer["id"], CorrectionInput(paddle_id=order["paddle_id"], reason="deformed ref"), "c1")
    _drain()
    refit = handover.summary(run["id"])["latest_refit_run_id"]
    _approve(refit, reviewer)

    with pytest.raises(Problem) as stale:
        exports.publication(run["id"])
    assert stale.value.code == "release_superseded"

    live = exports.batch_publication(run["id"])
    assert live["release_id"] == refit
    assert live["batch"]["generation"] == 1
    assert live["lineage"]["excluded_ids"] == [order["paddle_id"]]


def test_sign_and_correction_serialize_by_posting_order():
    analyst, reviewer = _ids()
    dataset = _run_dataset()
    run = _base_run(analyst, dataset)
    _approve(run["id"], reviewer)
    order = handover.list_orders(run["id"], "issued", 1, 0)["items"][0]
    issued_seq = max(
        row["seq"] for row in _all_ledger(run["id"])
        if row["paddle_id"] == order["paddle_id"] and row["kind"] == "order.issued")

    # Correction first: the later sign is refused, and it posts after the original order.
    handover.register_correction(
        run["id"], reviewer["id"], CorrectionInput(paddle_id=order["paddle_id"], reason="deformed ref"), "c1")
    from src.errors import Problem
    with pytest.raises(Problem):
        handover.sign(run["id"], order["id"], reviewer["id"], "late-sign")
    correction_seq = next(row["seq"] for row in _all_ledger(run["id"]) if row["kind"] == "correction.registered")
    assert issued_seq < correction_seq
