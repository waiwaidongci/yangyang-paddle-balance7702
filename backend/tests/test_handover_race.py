"""Concurrency: a sign and a correction racing settle by row-lock posting order."""
import threading

import pytest

from src.database import pool
from src.enums import Verdict
from src.errors import Problem
from src.models import users
from src.schemas.handover import CorrectionInput
from src.schemas.reviews import ReviewInput
from src.schemas.runs import RunInput
from src.services import compute, handover, reviews, runs


pytestmark = pytest.mark.usefixtures("seeded")


def _prepare():
    with pool.connection() as conn:
        analyst = users.by_username(conn, "analyst")
        reviewer = users.by_username(conn, "reviewer")
        dataset = conn.execute(
            "SELECT * FROM datasets WHERE name='paddle-trim-H5.csv'").fetchone()
    run = runs.submit(RunInput(dataset_id=dataset["id"]), analyst["id"], "race-base")
    while compute.process_one():
        pass
    reviews.decide(run["id"], reviewer["id"],
                   ReviewInput(verdict=Verdict.APPROVE, note="approved for race test"))
    order = handover.list_orders(run["id"], "issued", 1, 0)["items"][0]
    return reviewer, run, order


def _outcome(fn):
    try:
        return ("ok", fn())
    except Problem as error:
        return ("problem", error.code)


def test_race_sign_and_correction_never_double_dispatch(seeded):
    reviewer, run, order = _prepare()
    barrier = threading.Barrier(2)

    def signer():
        barrier.wait()
        return _outcome(lambda: handover.sign(run["id"], order["id"], reviewer["id"], "race-sign"))

    def corrector():
        barrier.wait()
        return _outcome(lambda: handover.register_correction(
            run["id"], reviewer["id"],
            CorrectionInput(paddle_id=order["paddle_id"], reason="deformed reference during race"),
            "race-corr"))

    results = {}
    threads = [threading.Thread(target=lambda: results.__setitem__("sign", signer())),
               threading.Thread(target=lambda: results.__setitem__("corr", corrector()))]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    sign_status, sign_value = results["sign"]
    corr_status, corr_value = results["corr"]
    assert corr_status == "ok", results
    # Whatever the ordering, at most one receipt and one live line exist for the paddle.
    with pool.connection() as conn:
        receipts = conn.execute(
            "SELECT count(*) AS c FROM handover_receipts WHERE order_id=%s", (order["id"],)
        ).fetchone()["c"]
        live = conn.execute(
            "SELECT count(*) AS c FROM handover_orders WHERE batch_run_id=%s AND paddle_id=%s "
            "AND state IN ('issued','signed')", (run["id"], order["paddle_id"])).fetchone()["c"]
        batch_state = conn.execute(
            "SELECT state FROM handover_batches WHERE run_id=%s", (run["id"],)).fetchone()["state"]
    assert receipts <= 1
    assert live == 1
    assert batch_state == "suspended"
    if sign_status == "ok":
        # The sign won the posting race; its receipt stands.
        assert receipts == 1
    else:
        assert sign_value == "signing_paused"
        assert receipts == 0
