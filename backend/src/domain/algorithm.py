"""Detect joint left-right asymmetry with robust fitted covariance."""
import numpy as np
from scipy.stats import chi2
from sklearn.covariance import MinCovDet
from sklearn.preprocessing import RobustScaler

from src.domain.numeric import matrix, number


CHANNELS = ("mass_asym_g", "flex_asym_mm", "trim_moment_ncm")


def evaluate(rows, params):
    measured = matrix(rows, CHANNELS)
    scale = RobustScaler().fit(measured)
    standardized = scale.transform(measured)
    if np.linalg.matrix_rank(standardized - standardized.mean(axis=0)) < len(CHANNELS):
        raise ValueError("The reference paddles do not span all three asymmetry channels.")
    fit = MinCovDet(random_state=24).fit(standardized)
    if np.linalg.matrix_rank(fit.covariance_) < len(CHANNELS):
        raise ValueError("The robust reference covariance is singular.")
    distances = fit.mahalanobis(standardized)
    cutoff = float(chi2.ppf(params.confidence, df=len(CHANNELS)))
    center_delta = standardized - fit.location_
    contribution = center_delta * (center_delta @ fit.precision_)
    leading = np.argmax(np.abs(contribution), axis=1)
    flagged = distances > cutoff
    ordered = np.argsort(-distances, kind="stable")
    physical_covariance = fit.covariance_ * np.outer(scale.scale_, scale.scale_)

    return {
        "metrics": {
            "inlier_share": number(np.mean(~flagged)),
            "median_robust_distance": number(np.median(distances)),
            "reference_support": int(fit.support_.sum()),
        },
        "diagnostics": {
            "squared_distance_cutoff": number(cutoff),
            "chi_square_degrees_of_freedom": len(CHANNELS),
            "channel_order": CHANNELS,
            "robust_center_in_measurement_units": list(map(number, scale.inverse_transform([fit.location_])[0])),
            "robust_covariance_in_measurement_units": [list(map(number, row)) for row in physical_covariance],
            "attribution": "largest absolute channel term in the squared distance; retest guidance",
        },
        "records": [
            {"id": rows[i]["id"], "robust_distance": number(distances[i]),
             "largest_channel_term": CHANNELS[leading[i]],
             "channel_term": number(contribution[i, leading[i]]), "review": bool(flagged[i])}
            for i in ordered
        ],
    }
