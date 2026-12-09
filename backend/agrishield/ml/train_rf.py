"""Train and evaluate the Random Forest severity classifier on CropDamage-Bench patches.

Each tile from `agrishield.ml.cropdamage` is cut into square patches (default 32 px = 320 m, about the size
of a large field). A patch is kept when enough of it is labelled cropland with valid imagery. Its label is
the severity band of the *ground-truth* damaged share (satellite-product labels, not the NDVI rule), and
its features come from `severity_rf.field_features`, the same function the live pipeline uses.

Splits reuse `split_by_group` on the event id, so no event contributes patches to two splits. Hyper-
parameters are chosen on validation macro-F1; the final model is refit on train+val and reported on test
only, next to the rule-based method on the same patches. The report starts as `pending_client_review`.

    python -m agrishield.ml.train_rf --manifest DIR/manifest.json --out runs/rf1
"""

from __future__ import annotations

import argparse
import itertools
import json
import time
from collections import defaultdict
from datetime import UTC, datetime
from pathlib import Path

import joblib
import numpy as np
import sklearn
from sklearn.ensemble import RandomForestClassifier
from sklearn.inspection import permutation_importance
from sklearn.metrics import (
    accuracy_score,
    balanced_accuracy_score,
    cohen_kappa_score,
    confusion_matrix,
    f1_score,
    precision_recall_fscore_support,
)

from .severity import SEVERITY_CLASSES, severity_index
from .severity_rf import (
    BUNDLE_FORMAT,
    FUSION_FEATURES,
    OPTICAL_FEATURES,
    field_features,
    optical_layers,
    sar_layers,
    sha256_file,
)
from .splits import Sample, split_by_group

LABELS = list(range(len(SEVERITY_CLASSES)))
GRID = {"max_depth": [None, 16, 8], "min_samples_leaf": [1, 5, 20], "max_features": ["sqrt", 0.33]}


def tile_patches(entry: dict, patch: int, min_valid: float) -> list[dict]:
    d = np.load(entry["path"])
    x, y, valid = d["x"], d["y"].astype(bool), d["valid"]
    pre = {"B03": x[0], "B04": x[1], "B08": x[2], "B11": x[3]}
    post = {"B03": x[4], "B04": x[5], "B08": x[6], "B11": x[7]}
    opt = optical_layers(pre, post)
    sar, s1_valid = None, None
    if "s1" in d.files:
        s1 = d["s1"]
        sar, s1_valid = sar_layers(s1[0], s1[1], s1[2], s1[3]), d["s1_valid"]
    rows = []
    h, w = y.shape
    for r, c in itertools.product(range(0, h - patch + 1, patch), range(0, w - patch + 1, patch)):
        sl = (slice(r, r + patch), slice(c, c + patch))
        v = valid[sl]
        if v.mean() < min_valid:
            continue
        o_vec, f_vec = field_features(
            {k: a[sl] for k, a in opt.items()},
            v,
            {k: a[sl] for k, a in sar.items()} if sar is not None else None,
            s1_valid[sl] if s1_valid is not None else None,
        )
        if not np.all(np.isfinite(o_vec)):
            continue
        frac = float(y[sl][v].mean())
        rows.append(
            {
                "sample_id": entry["sample_id"],
                "region": entry["region"],
                "hazard": entry.get("hazard"),
                "frac": frac,
                "label": severity_index(frac),
                "optical": o_vec,
                "fusion": f_vec if f_vec is not None and np.all(np.isfinite(f_vec)) else None,
                "rule_label": severity_index(float(o_vec[OPTICAL_FEATURES.index("frac_rule_damage")])),
            }
        )
    return rows


def _xy(rows: list[dict], variant: str):
    rows = [r for r in rows if r[variant] is not None]
    if not rows:
        return rows, np.empty((0, 0)), np.empty(0, int)
    return rows, np.stack([r[variant] for r in rows]), np.array([r["label"] for r in rows])


def classification_metrics(y_true, y_pred) -> dict:
    p, r, f, s = precision_recall_fscore_support(y_true, y_pred, labels=LABELS, zero_division=0)
    return {
        "n": len(y_true),
        "accuracy": round(float(accuracy_score(y_true, y_pred)), 4),
        "balanced_accuracy": round(float(balanced_accuracy_score(y_true, y_pred)), 4),
        "macro_f1": round(
            float(f1_score(y_true, y_pred, labels=LABELS, average="macro", zero_division=0)), 4
        ),
        "weighted_f1": round(
            float(f1_score(y_true, y_pred, labels=LABELS, average="weighted", zero_division=0)), 4
        ),
        "qwk": round(float(cohen_kappa_score(y_true, y_pred, labels=LABELS, weights="quadratic")), 4),
        "within_one_class": round(float(np.mean(np.abs(np.asarray(y_true) - np.asarray(y_pred)) <= 1)), 4),
        "per_class": {
            SEVERITY_CLASSES[i]: {
                "precision": round(float(p[i]), 4),
                "recall": round(float(r[i]), 4),
                "f1": round(float(f[i]), 4),
                "support": int(s[i]),
            }
            for i in LABELS
        },
        "confusion_matrix": {
            "labels": list(SEVERITY_CLASSES),
            "rows_true_cols_pred": confusion_matrix(y_true, y_pred, labels=LABELS).tolist(),
        },
    }


def event_bootstrap_ci(rows, y_pred, n_boot=1000, seed=0) -> list[float] | None:
    """95 % CI of macro-F1, resampling whole events (patches of one event are correlated)."""
    by_event = defaultdict(list)
    for i, r in enumerate(rows):
        by_event[r["region"]].append(i)
    events = list(by_event)
    if len(events) < 3:
        return None
    y_true = np.array([r["label"] for r in rows])
    rng = np.random.default_rng(seed)
    scores = []
    for _ in range(n_boot):
        idx = np.concatenate([by_event[e] for e in rng.choice(events, size=len(events), replace=True)])
        scores.append(f1_score(y_true[idx], y_pred[idx], labels=LABELS, average="macro", zero_division=0))
    return [round(float(np.quantile(scores, 0.025)), 4), round(float(np.quantile(scores, 0.975)), 4)]


def _rf(params: dict, n_estimators: int, seed: int) -> RandomForestClassifier:
    return RandomForestClassifier(
        n_estimators=n_estimators, class_weight="balanced_subsample", n_jobs=-1, random_state=seed, **params
    )


def fit_variant(variant, names, train_rows, val_rows, test_rows, args) -> tuple[RandomForestClassifier, dict]:
    _, xtr, ytr = _xy(train_rows, variant)
    _, xva, yva = _xy(val_rows, variant)
    trows, xte, yte = _xy(test_rows, variant)
    if not len(ytr) or not len(yva) or not len(yte):
        raise SystemExit(f"{variant}: empty split (train={len(ytr)} val={len(yva)} test={len(yte)})")
    search = []
    for values in itertools.product(*GRID.values()):
        params = dict(zip(GRID, values, strict=True))
        clf = _rf(params, args.search_trees, args.seed).fit(xtr, ytr)
        score = f1_score(yva, clf.predict(xva), labels=LABELS, average="macro", zero_division=0)
        search.append({"params": params, "val_macro_f1": round(float(score), 4)})
        print(json.dumps({"variant": variant, **search[-1]}), flush=True)
    best = max(search, key=lambda s: s["val_macro_f1"])
    clf = _rf(best["params"], args.trees, args.seed).fit(np.vstack([xtr, xva]), np.concatenate([ytr, yva]))
    pred = clf.predict(xte)
    rule_pred = np.array([r["rule_label"] for r in trows])
    by_hazard = {}
    for hz in sorted({r["hazard"] for r in trows if r["hazard"]}):
        m = np.array([r["hazard"] == hz for r in trows])
        by_hazard[hz] = {
            "events": len({r["region"] for r, keep in zip(trows, m, strict=True) if keep}),
            "rf": classification_metrics(yte[m], pred[m]),
            "rule": classification_metrics(yte[m], rule_pred[m]),
        }
    perm = permutation_importance(
        clf, xte, yte, scoring="f1_macro", n_repeats=5, random_state=args.seed, n_jobs=-1
    )

    def top(vals):
        return [
            {"feature": names[i], "importance": round(float(vals[i]), 5)} for i in np.argsort(vals)[::-1][:15]
        ]

    result = {
        "features": list(names),
        "hyperparameter_search": search,
        "best_params": best["params"],
        "n_estimators": args.trees,
        "train_patches": len(ytr),
        "val_patches": len(yva),
        "test_patches": len(yte),
        "test_events": len({r["region"] for r in trows}),
        "train_class_counts": {SEVERITY_CLASSES[i]: int((ytr == i).sum()) for i in LABELS},
        "test": {
            **classification_metrics(yte, pred),
            "macro_f1_ci95_event_bootstrap": event_bootstrap_ci(trows, pred),
        },
        "rule_based_baseline_same_test_patches": {
            **classification_metrics(yte, rule_pred),
            "macro_f1_ci95_event_bootstrap": event_bootstrap_ci(trows, rule_pred),
        },
        "by_hazard": by_hazard,
        "feature_importance_mdi_top15": top(clf.feature_importances_),
        "feature_importance_permutation_test_top15": top(perm.importances_mean),
    }
    return clf, result


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--manifest", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--patch", type=int, default=32)
    ap.add_argument("--min-valid", type=float, default=0.5)
    ap.add_argument("--val-frac", type=float, default=0.2)
    ap.add_argument("--test-frac", type=float, default=0.2)
    ap.add_argument("--trees", type=int, default=500)
    ap.add_argument("--search-trees", type=int, default=150)
    ap.add_argument("--seed", type=int, default=0)
    ap.add_argument("--dataset-version", default="cropdamage-bench-v1")
    ap.add_argument("--code-version", default="dev")
    args = ap.parse_args(argv)

    t0 = time.time()
    entries = json.loads(Path(args.manifest).read_text(encoding="utf-8"))
    by_id = {e["sample_id"]: e for e in entries}
    splits = split_by_group(
        [Sample(e["sample_id"], e["region"], e["season"]) for e in entries],
        val_frac=args.val_frac,
        test_frac=args.test_frac,
    )
    rows = {k: [] for k in splits}
    for k, samples in splits.items():
        for s in samples:
            rows[k] += tile_patches(by_id[s.sample_id], args.patch, args.min_valid)
    print(json.dumps({k: {"tiles": len(splits[k]), "patches": len(v)} for k, v in rows.items()}), flush=True)

    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    (out / "splits.json").write_text(
        json.dumps({k: [s.sample_id for s in v] for k, v in splits.items()}, indent=1)
    )
    models, results = {}, {}
    for variant, names in (("optical", OPTICAL_FEATURES), ("fusion", FUSION_FEATURES)):
        try:
            models[variant], results[variant] = fit_variant(
                variant, names, rows["train"], rows["val"], rows["test"], args
            )
        except SystemExit as exc:
            if variant == "optical":
                raise
            results[variant] = {"skipped": str(exc)}
    # Ablation: does SAR help on the very same test patches?
    if "fusion" in models:
        both = [r for r in rows["test"] if r["fusion"] is not None]
        yb = np.array([r["label"] for r in both])
        results["sar_ablation_same_test_patches"] = {
            "n": len(both),
            "optical_macro_f1": round(
                float(
                    f1_score(
                        yb,
                        models["optical"].predict(np.stack([r["optical"] for r in both])),
                        labels=LABELS,
                        average="macro",
                        zero_division=0,
                    )
                ),
                4,
            ),
            "fusion_macro_f1": round(
                float(
                    f1_score(
                        yb,
                        models["fusion"].predict(np.stack([r["fusion"] for r in both])),
                        labels=LABELS,
                        average="macro",
                        zero_division=0,
                    )
                ),
                4,
            ),
        }

    bundle_path = out / "rf_severity.joblib"
    joblib.dump({"format": BUNDLE_FORMAT, "models": models, "classes": list(SEVERITY_CLASSES)}, bundle_path)
    n_test_events = len({r["region"] for r in rows["test"]})
    report = {
        "report_type": "agrishield.rf_severity_evaluation/1",
        "generated_at": datetime.now(UTC).isoformat(),
        "model_name": "random-forest-severity",
        "model_version": f"rf-sev-{time.strftime('%Y%m%d')}",
        "dataset_version": args.dataset_version,
        "code_version": args.code_version,
        "sklearn_version": sklearn.__version__,
        "bundle_sha256": sha256_file(bundle_path),
        "classes": list(SEVERITY_CLASSES),
        "severity_definition": "share of labelled cropland damaged: none <5%, low <20%, moderate <40%, "
        "high <70%, severe >=70%",
        "label_protocol": "CropDamage-Bench v1 labels: GFM flood extent / MODIS+dNBR burned area on cropland "
        "(satellite-derived, not field-verified)",
        "patch_px": args.patch,
        "patch_m": args.patch * 10,
        "min_labelled_valid_fraction": args.min_valid,
        "split": {
            "method": "group by event id (split_by_group)",
            "val_frac": args.val_frac,
            "test_frac": args.test_frac,
            "test_events": n_test_events,
        },
        **results,
        "limitations": [
            "Labels are satellite-derived (flood extent, burned area), not field surveys or adjuster reports.",
            "Patches of one event are spatially correlated; the confidence interval resamples whole events.",
            "Trained on flood and fire events only; drought, hail, pests and wind damage are not represented.",
            "Metrics apply only to the regions, seasons and sensors present in the test events.",
        ],
        "approval": {"status": "pending_client_review", "approved_by": None, "approved_at": None},
        "minutes": round((time.time() - t0) / 60, 1),
    }
    if n_test_events < 30:
        report["limitations"].insert(
            0, f"PILOT: only {n_test_events} test events; treat metrics as indicative."
        )
    (out / "evaluation_report.json").write_text(json.dumps(report, indent=2), encoding="utf-8")
    summary = {
        v: {k: results[v].get(k) for k in ("test", "rule_based_baseline_same_test_patches")}
        for v in ("optical", "fusion")
        if "test" in results.get(v, {})
    }
    for v in summary.values():
        for m in v.values():
            m.pop("per_class", None)
    print(
        json.dumps(
            {
                "summary": summary,
                "ablation": results.get("sar_ablation_same_test_patches"),
                "minutes": report["minutes"],
            },
            indent=1,
        )
    )


if __name__ == "__main__":  # pragma: no cover
    main()
