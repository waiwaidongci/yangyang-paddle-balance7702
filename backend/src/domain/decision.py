"""Handoff criterion for 皮艇桨叶配平复核."""


RULE = {"metric": 'inlier_share', "operator": '>=', "threshold": 0.75,
        "success_action": 'release_paddle_trim_checks', "fallback_action": 'repeat_paddle_reference_balance'}


def handoff(result):
    value = result["metrics"][RULE["metric"]]
    eligible = value >= RULE["threshold"]
    return {
        **RULE, "observed": value, "eligible": eligible,
        "action": RULE["success_action"] if eligible else RULE["fallback_action"],
        "review_ids": [row["id"] for row in result["records"] if row["review"]],
    }
