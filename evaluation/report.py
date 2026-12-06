"""Final report table, Step 5.8 (R1).

Merges the final results of every evaluation step against the targets in
thresholds.yaml into one table. Each row is met, not met, partially met,
pending or invalid, with a link to its evidence. This table, not memory and
not intention, is what goes into the Phase B book and the defense slides.

What the report enforces
  Only final results count. Files are read from evaluation/results/ itself,
  never from results/dev_runs/, and only when they say "status": "FINAL" and
  state their methodology. Any other file is listed as invalid, not scored.
  A missing file is pending, never a guess.
  Subject results are judged per subject as well as overall (D9). Every
  value must meet the target for met, none for not met, otherwise the row is
  partially met. IRR has no pooled value at all, one per subject panel.
  Values are compared with the target exactly as written, without rounding.

The results file contract, which each compute script writes
  {
    "status": "FINAL",
    "methodology": "how it was measured" (text or an object, not empty),
    "overall": {"<metric key>": number},
    "per_subject": {"<subject>": {"<metric key>": number}}  (optional)
  }
The critic stress test keeps its own richer layout under "metrics" and is
read through it.

Usage, from backend/
  .venv/bin/python ../evaluation/report.py
Writes results/report.json and results/report.md. --results and --out point
it elsewhere, which the tests use.
"""
from __future__ import annotations

import argparse
import json
import math
import operator
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Optional

import yaml

EVAL_DIR = Path(__file__).resolve().parent
RESULTS_DIR = EVAL_DIR / "results"
THRESHOLDS_FILE = EVAL_DIR / "thresholds.yaml"

MET, NOT_MET, PARTIAL = "met", "not met", "partially met"
PENDING, INVALID, REPORTED = "pending", "invalid", "reported"


@dataclass(frozen=True)
class Metric:
    threshold_key: str
    requirement: str
    label: str
    higher_is_better: bool
    source: str
    value_key: str
    produced_by: str
    # False means only per subject values are judged (IRR, D9)
    has_overall: bool = True


# One row per target in thresholds.yaml. A test fails when a target is added
# there without a row here.
METRICS: tuple[Metric, ...] = (
    Metric("bertscore_f1", "FR4", "BERTScore F1 (xlm-roberta-large)", True,
           "nlp_metrics.json", "bertscore_f1", "compute_nlp_metrics.py, Step 5.3"),
    Metric("rouge_l", "FR4", "ROUGE-L (Hebrew tokenizer)", True,
           "nlp_metrics.json", "rouge_l", "compute_nlp_metrics.py, Step 5.3"),
    Metric("bleu", "FR4", "BLEU (sacrebleu intl)", True,
           "nlp_metrics.json", "bleu", "compute_nlp_metrics.py, Step 5.3"),
    Metric("irr_fleiss_kappa", "Step 5.5", "Inter-rater reliability, Fleiss' kappa", True,
           "irr.json", "fleiss_kappa", "compute_irr.py, Step 5.5", has_overall=False),
    Metric("car_percent", "Step 5.5", "Curriculum adaptation rate, %", True,
           "car.json", "car_percent", "compute_car.py, Step 5.5"),
    Metric("ngs", "Step 5.6", "Normalized learning gain", True,
           "behavioral.json", "ngs", "compute_behavioral_metrics.py, Step 5.6"),
    Metric("generation_latency_seconds_p95", "NFR2b", "Generation latency p95, s", False,
           "load_test.json", "generation_latency_seconds_p95", "load test, Step 5.7"),
    Metric("tutor_turn_latency_seconds_p95", "NFR2a", "Tutor turn latency p95, s", False,
           "load_test.json", "tutor_turn_latency_seconds_p95", "load test, Step 5.7"),
    Metric("uptime_percent", "NFR6", "Uptime over the measured window, %", True,
           "load_test.json", "uptime_percent", "uptime check, Step 5.7"),
)

# Reported with their numbers but without a verdict, the book sets no target
CRITIC_FILE = "critic_stress.json"
SUS_FILE = "behavioral.json"

# Requirements the book states without a number in thresholds.yaml. They need
# a verdict source before the Definition of Done can be met.
NOT_JUDGED = (
    ("NFR1", "UI response under 2 s"),
    ("NFR3", "Sync within 500 ms"),
    ("NFR4", "Role based access control"),
    ("NFR5", "Telemetry anonymization"),
    ("NFR7", "Graceful degradation"),
    ("NFR8", "Loading indicators"),
)


def load_thresholds(path: Path = THRESHOLDS_FILE) -> dict[str, float]:
    return yaml.safe_load(path.read_text(encoding="utf-8"))


def _is_number(value: Any) -> bool:
    return (
        isinstance(value, (int, float))
        and not isinstance(value, bool)
        and math.isfinite(value)
    )


def read_final(results_dir: Path, name: str) -> tuple[Optional[dict], Optional[str]]:
    """The parsed file, or a reason it cannot be scored. (None, None) means
    the file does not exist, which is pending rather than invalid."""
    path = results_dir / name
    if not path.is_file():
        return None, None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        return None, f"{name} cannot be read: {exc}"
    if not isinstance(data, dict):
        return None, f"{name} is not a JSON object"
    if data.get("status") != "FINAL":
        return None, f"{name} has status {data.get('status')!r}, only FINAL results count (R1)"
    if not data.get("methodology"):
        return None, f"{name} states no methodology"
    return data, None


def judge(values: list[float], target: float, higher_is_better: bool) -> str:
    meets: Callable[[float, float], bool] = operator.ge if higher_is_better else operator.le
    passed = [meets(value, target) for value in values]
    if all(passed):
        return MET
    if not any(passed):
        return NOT_MET
    return PARTIAL


def score_metric(metric: Metric, target: float, results_dir: Path) -> dict:
    row = {
        "requirement": metric.requirement,
        "metric": metric.label,
        "threshold_key": metric.threshold_key,
        "target": f"{'>=' if metric.higher_is_better else '<='} {target}",
        "evidence": metric.source,
        "produced_by": metric.produced_by,
        "overall": None,
        "per_subject": {},
    }
    data, problem = read_final(results_dir, metric.source)
    if problem:
        return {**row, "status": INVALID, "reason": problem}
    if data is None:
        return {**row, "status": PENDING, "reason": f"{metric.source} does not exist yet"}

    values: list[float] = []
    if metric.has_overall:
        overall = (data.get("overall") or {}).get(metric.value_key)
        if not _is_number(overall):
            return {**row, "status": INVALID,
                    "reason": f"{metric.source} has no number at overall.{metric.value_key}"}
        row["overall"] = overall
        values.append(overall)
    for subject, block in sorted((data.get("per_subject") or {}).items()):
        value = (block or {}).get(metric.value_key)
        if not _is_number(value):
            return {**row, "status": INVALID,
                    "reason": f"{metric.source} has no number at per_subject.{subject}.{metric.value_key}"}
        row["per_subject"][subject] = value
        values.append(value)
    if not values:
        return {**row, "status": INVALID,
                "reason": f"{metric.source} has no per subject values for {metric.value_key}"}
    return {**row, "status": judge(values, target, metric.higher_is_better)}


def critic_row(results_dir: Path) -> dict:
    """FR3 evidence. The book sets no target for planted flaw detection, so
    the numbers are reported with their methodology and judged by nobody."""
    row = {
        "requirement": "FR3",
        "metric": "Critic planted flaw detection, F1 per flaw type",
        "target": "none set",
        "evidence": CRITIC_FILE,
        "produced_by": "critic_stress_test.py --final, Step 5.4",
    }
    data, problem = read_final(results_dir, CRITIC_FILE)
    if problem:
        return {**row, "status": INVALID, "reason": problem}
    if data is None:
        return {**row, "status": PENDING, "reason": f"{CRITIC_FILE} does not exist yet"}
    if not data.get("seeds_all_validated"):
        return {**row, "status": INVALID, "reason": "seeds are not all teacher validated (D26)"}
    overall = (data.get("metrics") or {}).get("overall") or {}
    per_flaw = {
        flaw: block.get("f1")
        for flaw, block in sorted((overall.get("per_flaw_type") or {}).items())
    }
    controls = (overall.get("controls") or {}).get("approval_rate")
    return {**row, "status": REPORTED, "f1_per_flaw_type": per_flaw,
            "control_approval_rate": controls}


def sus_row(results_dir: Path) -> dict:
    row = {
        "requirement": "Step 5.6",
        "metric": "System Usability Scale, teacher mean",
        "target": "none set",
        "evidence": SUS_FILE,
        "produced_by": "compute_behavioral_metrics.py, Step 5.6",
    }
    data, problem = read_final(results_dir, SUS_FILE)
    if problem:
        return {**row, "status": INVALID, "reason": problem}
    value = ((data or {}).get("overall") or {}).get("sus_mean")
    if data is None or value is None:
        return {**row, "status": PENDING, "reason": "no SUS scores recorded yet"}
    if not _is_number(value):
        return {**row, "status": INVALID, "reason": f"{SUS_FILE} overall.sus_mean is not a number"}
    return {**row, "status": REPORTED, "overall": value}


def build_report(results_dir: Path = RESULTS_DIR, thresholds_file: Path = THRESHOLDS_FILE) -> dict:
    thresholds = load_thresholds(thresholds_file)
    unmapped = sorted(set(thresholds) - {m.threshold_key for m in METRICS})
    if unmapped:
        raise ValueError(f"Targets with no report row: {unmapped}")
    rows = [score_metric(m, thresholds[m.threshold_key], results_dir) for m in METRICS]
    reported = [critic_row(results_dir), sus_row(results_dir)]
    counts: dict[str, int] = {}
    for row in rows:
        counts[row["status"]] = counts.get(row["status"], 0) + 1
    return {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "note": (
            "Only rows marked met, not met or partially met are results. "
            "Pending and invalid rows are targets with no final evidence (R1)."
        ),
        "counts": counts,
        "targets": rows,
        "reported_without_target": reported,
        "not_judged_here": [
            {"requirement": req, "description": text} for req, text in NOT_JUDGED
        ],
    }


def _format_value(row: dict) -> str:
    parts = []
    if row.get("overall") is not None:
        parts.append(f"overall {row['overall']}")
    parts += [f"{subject} {value}" for subject, value in (row.get("per_subject") or {}).items()]
    if row.get("f1_per_flaw_type"):
        parts += [f"{flaw} {f1}" for flaw, f1 in row["f1_per_flaw_type"].items()]
        parts.append(f"controls approved {row.get('control_approval_rate')}")
    return ", ".join(parts) if parts else row.get("reason", "")


def render_markdown(report: dict) -> str:
    lines = [
        "# Phase B evaluation report",
        "",
        f"Generated {report['generated_at']} by `evaluation/report.py` (Step 5.8).",
        "",
        f"**{report['note']}**",
        "",
        "| Requirement | Metric | Target | Result | Status | Evidence |",
        "|---|---|---|---|---|---|",
    ]
    for row in report["targets"] + report["reported_without_target"]:
        lines.append(
            f"| {row['requirement']} | {row['metric']} | {row['target']} | "
            f"{_format_value(row)} | **{row['status']}** | "
            f"[{row['evidence']}]({row['evidence']}) ({row['produced_by']}) |"
        )
    lines += [
        "",
        "## Not judged by this report",
        "",
        "These requirements have no number in `thresholds.yaml`, so this table "
        "gives them no verdict. Each needs a verdict source with its method "
        "before the Definition of Done is met.",
        "",
    ]
    lines += [f"- **{item['requirement']}**: {item['description']}" for item in report["not_judged_here"]]
    return "\n".join(lines) + "\n"


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--results", type=Path, default=RESULTS_DIR)
    parser.add_argument("--out", type=Path, default=RESULTS_DIR)
    args = parser.parse_args(argv)
    if args.results.resolve().name == "dev_runs":
        parser.error("DEV runs are never report evidence (R1)")

    report = build_report(args.results)
    args.out.mkdir(parents=True, exist_ok=True)
    (args.out / "report.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    markdown = render_markdown(report)
    (args.out / "report.md").write_text(markdown, encoding="utf-8")
    print(markdown)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
