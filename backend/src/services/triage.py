"""Return bounded, ordered review candidates from the batch's live judgment."""
from src.database import pool
from src.enums import RunState
from src.errors import Problem
from src.models import handover
from src.services.runs import detail


def _live_run_id(run_id):
    with pool.connection() as conn:
        batch = handover.batch_for_run(conn, run_id)
    return batch["current_run_id"] if batch is not None else run_id


def candidates(run_id, limit, offset):
    run = detail(_live_run_id(run_id))
    if run["state"] != RunState.SUCCEEDED:
        raise Problem(409, "triage_not_ready", "Triage requires a successful run.")
    result = run["report"]
    flagged = [record for record in result["artifact"]["records"] if record["review"]]
    return {
        "run_id": run["id"],
        "next_action": result["handoff"]["action"],
        "total": len(flagged),
        "offset": offset,
        "items": flagged[offset:offset + limit],
    }
