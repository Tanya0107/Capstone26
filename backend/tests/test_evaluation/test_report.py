"""Final report table tests (Step 5.8, R1).

The report is what reaches the book, so what matters most is what it refuses:
DEV runs, files without a methodology, missing values and pooled IRR. Each
refusal is pinned here, next to the met, not met and partial verdicts.
"""
import importlib.util
import json
import sys
from pathlib import Path

import pytest

EVAL_DIR = Path(__file__).resolve().parents[3] / "evaluation"
_spec = importlib.util.spec_from_file_location("evaluation_report", EVAL_DIR / "report.py")
report = importlib.util.module_from_spec(_spec)
sys.modules["evaluation_report"] = report
_spec.loader.exec_module(report)

FINAL = {"status": "FINAL", "methodology": "stated"}


def write(directory: Path, name: str, data: dict) -> None:
    (directory / name).write_text(json.dumps(data), encoding="utf-8")


def row(built: dict, key: str) -> dict:
    return next(r for r in built["targets"] if r["threshold_key"] == key)


def test_every_target_has_a_row():
    thresholds = report.load_thresholds()
    assert set(thresholds) == {m.threshold_key for m in report.METRICS}


def test_unmapped_target_is_an_error(tmp_path):
    extra = tmp_path / "thresholds.yaml"
    extra.write_text(report.THRESHOLDS_FILE.read_text() + "new_metric: 1\n")
    with pytest.raises(ValueError, match="new_metric"):
        report.build_report(tmp_path, extra)


def test_no_results_means_everything_pending(tmp_path):
    built = report.build_report(tmp_path)
    assert built["counts"] == {"pending": len(report.METRICS)}
    assert {r["status"] for r in built["reported_without_target"]} == {"pending"}


def test_committed_results_are_all_scorable():
    """A results file committed under evaluation/results/ that the report
    cannot score is a broken contract, caught here rather than in the book."""
    built = report.build_report()
    rows = built["targets"] + built["reported_without_target"]
    assert [r["reason"] for r in rows if r["status"] == "invalid"] == []


def test_dev_runs_are_never_read(tmp_path):
    dev = tmp_path / "dev_runs"
    dev.mkdir()
    write(dev, "nlp_metrics.json", {**FINAL, "overall": {"rouge_l": 0.9}})
    assert row(report.build_report(tmp_path), "rouge_l")["status"] == "pending"
    with pytest.raises(SystemExit):
        report.main(["--results", str(dev), "--out", str(tmp_path / "out")])


@pytest.mark.parametrize("data", [
    {"status": "DEV", "methodology": "stated", "overall": {"rouge_l": 0.9}},
    {"status": "FINAL", "overall": {"rouge_l": 0.9}},
    {**FINAL, "overall": {"rouge_l": True}},
    {**FINAL, "overall": {"rouge_l": "0.9"}},
    {**FINAL, "overall": {}},
    {**FINAL, "overall": {"rouge_l": 0.9}, "per_subject": {"math": {}}},
])
def test_unscorable_files_are_invalid_not_scored(tmp_path, data):
    write(tmp_path, "nlp_metrics.json", data)
    scored = row(report.build_report(tmp_path), "rouge_l")
    assert scored["status"] == "invalid"
    assert scored["reason"]


def test_unreadable_json_is_invalid(tmp_path):
    (tmp_path / "nlp_metrics.json").write_text("{not json", encoding="utf-8")
    assert row(report.build_report(tmp_path), "bleu")["status"] == "invalid"


@pytest.mark.parametrize(("overall", "subjects", "status"), [
    (0.60, {"math": 0.58, "history": 0.56}, "met"),
    (0.55, {"math": 0.55}, "met"),  # the target itself meets it, no rounding
    (0.40, {"math": 0.30, "history": 0.20}, "not met"),
    (0.60, {"math": 0.70, "history": 0.40}, "partially met"),
])
def test_per_subject_verdicts(tmp_path, overall, subjects, status):
    write(tmp_path, "nlp_metrics.json", {
        **FINAL,
        "overall": {"rouge_l": overall},
        "per_subject": {s: {"rouge_l": v} for s, v in subjects.items()},
    })
    scored = row(report.build_report(tmp_path), "rouge_l")
    assert scored["status"] == status
    assert scored["per_subject"] == dict(sorted(subjects.items()))


def test_irr_is_judged_per_subject_panel_never_pooled(tmp_path):
    write(tmp_path, "irr.json", {
        **FINAL,
        "overall": {"fleiss_kappa": 0.99},
        "per_subject": {"math": {"fleiss_kappa": 0.80}, "history": {"fleiss_kappa": 0.60}},
    })
    scored = row(report.build_report(tmp_path), "irr_fleiss_kappa")
    assert scored["overall"] is None
    assert scored["status"] == "partially met"


def test_irr_without_subject_panels_is_invalid(tmp_path):
    write(tmp_path, "irr.json", {**FINAL, "overall": {"fleiss_kappa": 0.9}})
    assert row(report.build_report(tmp_path), "irr_fleiss_kappa")["status"] == "invalid"


def test_latency_is_lower_is_better(tmp_path):
    write(tmp_path, "load_test.json", {**FINAL, "overall": {
        "generation_latency_seconds_p95": 600,
        "tutor_turn_latency_seconds_p95": 21.5,
        "uptime_percent": 99.9,
    }})
    built = report.build_report(tmp_path)
    assert row(built, "generation_latency_seconds_p95")["status"] == "met"
    assert row(built, "tutor_turn_latency_seconds_p95")["status"] == "not met"
    assert row(built, "uptime_percent")["status"] == "met"
    assert row(built, "generation_latency_seconds_p95")["target"] == "<= 900"


def test_critic_stress_needs_final_and_validated_seeds(tmp_path):
    metrics = {"overall": {
        "per_flaw_type": {"wrong_answer": {"f1": 0.97}, "factual_error": {"f1": 0.5}},
        "controls": {"approval_rate": 1.0},
    }}
    write(tmp_path, "critic_stress.json",
          {**FINAL, "seeds_all_validated": False, "metrics": metrics})
    critic = report.build_report(tmp_path)["reported_without_target"][0]
    assert critic["status"] == "invalid"

    write(tmp_path, "critic_stress.json",
          {**FINAL, "seeds_all_validated": True, "metrics": metrics})
    critic = report.build_report(tmp_path)["reported_without_target"][0]
    assert critic["status"] == "reported"
    assert critic["f1_per_flaw_type"] == {"factual_error": 0.5, "wrong_answer": 0.97}


def test_a_dev_critic_run_is_not_evidence(tmp_path):
    dev = json.loads((EVAL_DIR / "results/dev_runs/critic_stress_baseline.json").read_text())
    write(tmp_path, "critic_stress.json", dev)
    critic = report.build_report(tmp_path)["reported_without_target"][0]
    assert critic["status"] == "invalid"
    assert "R1" in critic["reason"]


def test_sus_is_reported_without_a_verdict(tmp_path):
    write(tmp_path, "behavioral.json", {**FINAL, "overall": {"ngs": 0.25, "sus_mean": 71.5}})
    built = report.build_report(tmp_path)
    assert row(built, "ngs")["status"] == "not met"
    sus = built["reported_without_target"][1]
    assert (sus["status"], sus["overall"]) == ("reported", 71.5)


def test_markdown_states_r1_and_links_evidence(tmp_path):
    out = tmp_path / "out"
    assert report.main(["--results", str(tmp_path), "--out", str(out)]) == 0
    markdown = (out / "report.md").read_text(encoding="utf-8")
    assert "Pending and invalid rows are targets" in markdown
    assert "[nlp_metrics.json](nlp_metrics.json)" in markdown
    assert "NFR4" in markdown
    saved = json.loads((out / "report.json").read_text(encoding="utf-8"))
    assert len(saved["targets"]) == len(report.METRICS)
