"""Deterministic simulated observations for the documented workflow."""
import numpy as np


def observation(i, rng):
    mass = rng.normal(0, 4.05)
    flex = 0.29 * mass + rng.normal(0, 1.14)
    trim = 0.7 * mass - 0.65 * flex + rng.normal(0, 1.35)
    if i % 21 == 1:
        flex -= 5.9
        trim += 6.1
    return {"mass_asym_g": mass, "flex_asym_mm": flex, "trim_moment_ncm": trim}


def sample_rows():
    rng = np.random.default_rng(570)
    rows = []
    for i in range(180):
        observation_data = observation(i, rng)
        values = {key: value.item() if isinstance(value, np.generic) else value
                  for key, value in observation_data.items()}
        rows.append({"id": f"paddle-bal-{i + 1:03d}", **values})
    return rows
