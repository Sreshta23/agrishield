"""Severity classes shared by the assessment pipeline, the rule baseline and the Random Forest classifier.

A severity band is defined by the share of the field's cropland that is damaged. The Random Forest is
trained to predict the band of the *ground-truth* damaged share from spectral/SAR change features, so its
labels never come from the rule-based method it is compared against.
"""

from __future__ import annotations

SEVERITY_BANDS = [(0.05, "none"), (0.20, "low"), (0.40, "moderate"), (0.70, "high"), (1.01, "severe")]
SEVERITY_CLASSES = tuple(label for _, label in SEVERITY_BANDS)


def severity_for(fraction: float) -> str:
    for upper, label in SEVERITY_BANDS:
        if fraction < upper:
            return label
    return "severe"


def severity_index(fraction: float) -> int:
    return SEVERITY_CLASSES.index(severity_for(fraction))
