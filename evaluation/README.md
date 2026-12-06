# Phase B Evaluation Harness (offline)

Computes the project's success-criteria metrics against the thresholds in
`thresholds.yaml`. **All thresholds are TARGETS until real runs prove
otherwise — never report them as achieved without a results file.**

Pipeline:
1. Author >= 5 gold-standard enrichment units in `gold_standard/` (JSON,
   CurriculumPackage-shaped). OPEN QUESTION Q8: who authors/validates them?
2. `python generate_candidates.py` — produce AI drafts for the same briefs.
3. `python compute_nlp_metrics.py` — BERTScore / ROUGE-L / BLEU vs references.
4. `python critic_stress_test.py` — planted-flaw detection accuracy (FR3).
   Seeds and authored plants live in `critic_stress/`. Run from `backend/`
   (`.venv/bin/python ../evaluation/critic_stress_test.py --dry-run` first).
   Writes DEV results under `results/dev_runs/` until every seed is teacher
   validated, see docs/DECISIONS.md D26.
   `--label NAME` keeps a run beside others (the baseline is `baseline`), and
   `--rescore --replay-leak-check` measures the deterministic leak check on a
   recorded run without new model calls (D27).
5. `python compute_irr.py ratings.csv` — Fleiss' kappa across 3 expert raters.
6. `python compute_behavioral_metrics.py telemetry_export.json` — ATT/TCV/HSR/NGS
   from the pilot (>= 10 students, book §Testing Process).
7. `report.py` (Step 5.8). Run from `backend/` as `.venv/bin/python ../evaluation/report.py`.
   Writes `results/report.json` and `results/report.md`: every target as met, not met,
   partially met, pending or invalid, with its evidence file. It reads only FINAL files in
   `results/` that state a methodology, never `results/dev_runs/`. The file contract every
   compute script must write is in its docstring (D31).
