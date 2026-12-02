"""Critic stress test harness (Step 5.4, R7 so no model is ever called).

Three things are pinned here. The numeric mutations must actually be wrong
by the same comparison the critic's guard uses, or a missed detection would
measure the mutator and not the critic. The seed and plant files must still
apply to their seeds, so an edit to either fails CI instead of failing a paid
run halfway. And the scoring must match hand computed figures.
"""
import importlib.util
import json
import sys
from pathlib import Path

import pytest

from app.agents.pipeline.answer_compare import answers_equivalent
from app.core.schemas import CriticIssue, CriticReport

EVAL_DIR = Path(__file__).resolve().parents[3] / "evaluation"
_spec = importlib.util.spec_from_file_location("critic_stress_test", EVAL_DIR / "critic_stress_test.py")
stress = importlib.util.module_from_spec(_spec)
# dataclasses resolves annotations through sys.modules, so register first
sys.modules[_spec.name] = stress
_spec.loader.exec_module(stress)


# ------------------------------------------------------ numeric mutations
@pytest.mark.parametrize("answer", [
    "17/12", "7/12", "4 1/4", "1 7/12", "½", "1¾", "0.05", "207", "-4", "10; 32", "536.25; 7.25",
])
@pytest.mark.parametrize("operator", stress.NUMERIC_OPERATORS)
def test_every_numeric_mutation_is_wrong_by_the_guard(answer, operator):
    mutated = stress.numeric_mutation(answer, operator)
    assert mutated is not None
    assert answers_equivalent(mutated, answer) is False
    assert answers_equivalent(answer, mutated) is False


@pytest.mark.parametrize("answer, operator, expected", [
    ("17/12", "off_by_one", "3/2"),
    ("4 1/4", "off_by_one", "5 1/4"),
    ("1¾", "sign_flip", "-1 3/4"),
    ("0.05", "off_by_one", "0.06"),
    ("0.05", "magnitude", "0.5"),
    ("536.25; 7.25", "magnitude", "5362.5; 7.25"),
    ("10; 32", "off_by_one", "11; 32"),
    ("-4", "sign_flip", "4"),
])
def test_numeric_mutation_values(answer, operator, expected):
    assert stress.numeric_mutation(answer, operator) == expected


@pytest.mark.parametrize("answer", [
    "1.125 כוסות, שווה ל-1 וה-1/8",
    "-(p/100)^2*100; 6.25",
    "חנות א'; 0.8",
    "דנה צודקת. 2/8 = 1/4",
])
def test_answers_with_words_or_algebra_are_not_mutated(answer):
    for operator in stress.NUMERIC_OPERATORS:
        assert stress.numeric_mutation(answer, operator) is None


def test_zero_has_no_sign_flip():
    assert stress.numeric_mutation("0", "sign_flip") is None


# ------------------------------------------------------- seeds and plants
@pytest.fixture(scope="module")
def seeds():
    return stress.load_seeds()


@pytest.fixture(scope="module")
def plants():
    return stress.load_plants()


def test_seed_orders_are_unique_and_exclusions_apply(seeds):
    for seed in seeds.values():
        assert len(seed.orders) == len(set(seed.orders)), seed.id
    # The gold unit restarts at 1 in its second lesson, renumbering fixes that
    assert seeds["gold_math_fractions_g5"].orders == [1, 2, 3]
    # The wrong seed answer is removed from the unit, not just left untargeted
    assert 5 not in seeds["dev_math_percent_g6"].orders


def test_no_seed_counts_as_validated_yet(seeds):
    """R1: the gold unit is DRAFT and DEV outputs never validate."""
    assert not any(seed.validated for seed in seeds.values())


def test_every_plant_applies_to_a_clean_target(seeds, plants):
    for plant in plants:
        seed = seeds[plant["seed"]]
        assert plant["flaw_type"] in stress.FLAW_TYPES, plant["id"]
        assert plant["order"] in seed.orders, plant["id"]
        assert not seed.contests(plant["order"], plant["flaw_type"]), plant["id"]
        assert plant["why"].strip(), plant["id"]
        stress.apply_plant(seed.lessons, plant)


def test_plants_never_touch_the_seed(seeds, plants):
    before = {sid: [l.model_dump() for l in seed.lessons] for sid, seed in seeds.items()}
    stress.build_cases(seeds, plants)
    after = {sid: [l.model_dump() for l in seed.lessons] for sid, seed in seeds.items()}
    assert before == after


def test_each_case_differs_from_its_seed_in_one_exercise_only(seeds, plants):
    for case in stress.build_cases(seeds, plants, control_repeats=1):
        seed = seeds[case.seed_id]
        original = {ex.order: ex.model_dump() for l in seed.lessons for ex in l.exercises}
        changed = {
            ex.order for l in case.lessons for ex in l.exercises
            if ex.model_dump() != original[ex.order]
        }
        if case.flaw_type == stress.CONTROL:
            assert changed == set(), case.case_id
        else:
            assert changed == {case.target_order}, case.case_id


def test_open_ended_seeds_get_no_numeric_cases(seeds, plants):
    for case in stress.build_cases(seeds, plants):
        if case.operator in stress.NUMERIC_OPERATORS:
            assert case.subject_type == "quantitative"


def test_replace_plant_requires_a_unique_match(seeds):
    plant = {
        "id": "bad", "seed": "dev_math_fractions_g5", "order": 1, "flaw_type": "ambiguous_prompt",
        "operator": "x", "field": "prompt", "op": "replace", "find": "not in the prompt", "text": "y",
    }
    with pytest.raises(ValueError):
        stress.apply_plant(seeds["dev_math_fractions_g5"].lessons, plant)


def test_select_cases_limits_per_type(seeds, plants):
    cases = stress.build_cases(seeds, plants)
    chosen = stress.select_cases(cases, only={"wrong_answer", "control"}, limit=3)
    kinds = [case.flaw_type for case in chosen]
    assert kinds.count("wrong_answer") == 3
    assert kinds.count("control") == 3
    again = stress.select_cases(cases, only={"wrong_answer", "control"}, limit=3)
    assert [c.case_id for c in chosen] == [c.case_id for c in again]


# ----------------------------------------------------------------- scoring
def _record(case_id, flaw, target, issues, approved, *, stype="quantitative",
            orders=(1, 2, 3), contested=(), operator="op"):
    return {
        "case_id": case_id, "seed_id": "s", "subject": "math", "subject_type": stype,
        "flaw_type": flaw, "operator": operator, "target_order": target,
        "exercise_orders": list(orders),
        "contested": [
            c if isinstance(c, dict) else {"order": c, "issue_types": None} for c in contested
        ],
        "approved": approved, "error": None,
        "issues": [{"exercise_order": o, "issue_type": t, "detail": "d"} for o, t in issues],
    }


def test_score_matches_hand_computed_figures():
    records = [
        # Hit on target, plus a false wrong_answer on clean exercise 3
        _record("a", "wrong_answer", 1, [(1, "wrong_answer"), (3, "wrong_answer")], False),
        # Missed, flagged on target as another type only
        _record("b", "wrong_answer", 2, [(2, "hallucinated_step")], False),
        # Missed entirely
        _record("c", "wrong_answer", 1, [], True),
        # Control with one flag on a contested exercise, which is not a false positive
        _record("d", "control", None, [(2, "wrong_answer")], False, contested=(2,)),
        # Errored case is excluded from every figure
        {**_record("e", "wrong_answer", 1, [(1, "wrong_answer")], False), "error": "boom"},
    ]
    metrics = stress.score(records)["metrics"]["overall"]
    wa = metrics["per_flaw_type"]["wrong_answer"]
    assert wa["cases"] == 3
    assert wa["true_positives"] == 1
    assert wa["false_positives"] == 1
    assert wa["recall"] == pytest.approx(1 / 3, abs=1e-4)
    assert wa["precision"] == 0.5
    assert wa["f1"] == pytest.approx(0.4, abs=1e-4)
    assert wa["lenient_recall"] == pytest.approx(2 / 3, abs=1e-4)
    assert wa["blocked_rate"] == pytest.approx(2 / 3, abs=1e-4)
    assert wa["flagged_on_target_as_other_type"] == {"hallucinated_step": 1}
    assert metrics["controls"] == {
        "cases": 1, "approved": 0, "approval_rate": 0.0, "flags_per_control_unit": 1.0,
        "without_uncontested_flags": 1,
    }
    assert metrics["flags_on_contested_exercises"] == 1
    # Clean exercises: 2 + 2 + 2 from the planted cases, 2 from the control
    assert metrics["clean_exercises_reviewed"] == 8
    assert metrics["false_positives_per_clean_exercise"] == 0.125
    assert metrics["cases_scored"] == 4


def test_score_splits_by_subject_type():
    records = [
        _record("q", "wrong_answer", 1, [(1, "wrong_answer")], False),
        _record("o", "factual_error", 1, [(1, "unsupported_claim")], True, stype="open_ended"),
    ]
    metrics = stress.score(records)["metrics"]
    assert metrics["quantitative"]["per_flaw_type"]["wrong_answer"]["recall"] == 1.0
    assert metrics["quantitative"]["per_flaw_type"]["factual_error"]["cases"] == 0
    assert metrics["open_ended"]["per_flaw_type"]["factual_error"]["recall"] == 0.0
    assert metrics["open_ended"]["per_flaw_type"]["factual_error"]["lenient_recall"] == 1.0


def test_flags_on_unknown_orders_are_counted_apart():
    records = [_record("u", "control", None, [(9, "wrong_answer")], False)]
    metrics = stress.score(records)["metrics"]["overall"]
    assert metrics["flags_on_unknown_exercise_orders"] == 1
    assert metrics["per_flaw_type"]["wrong_answer"]["false_positives"] == 0


# --------------------------------------------------- running, with a fake
class TargetFlaggingCritic:
    """Stands in for CriticAgent: flags the planted exercise with the type
    it was told to, so the runner and scorer can be checked end to end."""

    def __init__(self, flag_type):
        self.flag_type = flag_type

    async def run(self, state):
        issues = []
        if self.flag_type:
            issues.append(CriticIssue(exercise_order=1, issue_type=self.flag_type, detail="x"))
        state["critic_report"] = CriticReport(approved=not issues, issues=issues)
        return state


class ExplodingCritic:
    async def run(self, state):
        raise RuntimeError("provider down")


async def test_runner_records_resumes_and_scores(tmp_path, seeds, plants):
    cases = [
        case for case in stress.build_cases(seeds, plants, control_repeats=1)
        if case.seed_id == "dev_math_fractions_g5"
        and (case.flaw_type == "control" or case.case_id.endswith("off_by_one:ex1"))
    ]
    assert len(cases) == 2
    cases_file = tmp_path / "cases.jsonl"
    await stress.run_cases(
        cases, seeds, lambda: (TargetFlaggingCritic("wrong_answer"), None), "fake", cases_file,
    )
    records = stress.read_records(cases_file)
    assert {r["case_id"] for r in records} == {c.case_id for c in cases}

    # A rerun of one case replaces its earlier line rather than double counting
    await stress.run_cases(cases[:1], seeds, lambda: (ExplodingCritic(), None), "fake", cases_file)
    records = stress.read_records(cases_file)
    assert len(records) == 2
    errored = [r for r in records if r["error"]]
    assert len(errored) == 1 and "provider down" in errored[0]["error"]

    results = stress.build_results(records, seeds, final=False, model_name="fake", cases_file=cases_file)
    assert results["status"] == "DEV"
    assert "R1" in results["label"]
    assert results["cases_errored"] == 1
    json.dumps(results, ensure_ascii=False)


async def test_usage_meter_sums_every_attempt():
    class Inner:
        last_usage = None

        def __init__(self):
            self.n = 0

        async def complete(self, system, messages, *, json_mode=False):
            self.n += 1
            self.last_usage = {"input_tokens": 100, "output_tokens": 10}
            if self.n == 1:
                raise RuntimeError("transient")
            return "{}"

    meter = stress.UsageMeter(Inner())
    with pytest.raises(RuntimeError):
        await meter.complete("s", [])
    await meter.complete("s", [])
    assert (meter.calls, meter.input_tokens, meter.output_tokens) == (2, 200, 20)
    assert stress.estimate_cost("gpt-4o", 1_000_000, 100_000) == pytest.approx(3.5)


def test_final_refuses_unvalidated_seeds():
    with pytest.raises(SystemExit, match="not teacher validated"):
        stress.main(["--final", "--dry-run"])


def test_contest_limited_to_named_types():
    """A per type contest hides only those types. Exercise 2 is contested
    for hallucinated_step, so that flag is not a false positive, but a
    wrong_answer on the same exercise still is."""
    contested = ({"order": 2, "issue_types": ["hallucinated_step"]},)
    records = [
        _record("c", "control", None, [(2, "hallucinated_step"), (2, "wrong_answer")], False,
                contested=contested),
    ]
    metrics = stress.score(records)["metrics"]["overall"]
    assert metrics["flags_on_contested_exercises"] == 1
    assert metrics["per_flaw_type"]["wrong_answer"]["false_positives"] == 1
    assert metrics["per_flaw_type"]["hallucinated_step"]["false_positives"] == 0
    assert metrics["controls"]["without_uncontested_flags"] == 0
    # A partly contested exercise still counts as clean for the other types
    assert metrics["clean_exercises_reviewed"] == 3


def test_current_manifest_overrides_recorded_contests():
    """A before and after pair is scored under one definition: the
    manifest passed in wins over whatever the record carried."""
    record = _record("c", "control", None, [(2, "hallucinated_step")], False)
    assert stress.score([record])["metrics"]["overall"]["per_flaw_type"][
        "hallucinated_step"]["false_positives"] == 1
    override = {"s": [{"order": 2, "issue_types": ["hallucinated_step"]}]}
    assert stress.score([record], override)["metrics"]["overall"]["per_flaw_type"][
        "hallucinated_step"]["false_positives"] == 0


def test_records_from_before_per_type_contests_still_score():
    record = _record("c", "control", None, [(2, "wrong_answer")], False)
    del record["contested"]
    record["contested_orders"] = [2]
    assert stress.score([record])["metrics"]["overall"]["flags_on_contested_exercises"] == 1


def test_seed_contests_respect_issue_types(seeds):
    seed = seeds["dev_math_fractions_g5"]
    assert seed.contests(5, "hallucinated_step")
    assert not seed.contests(5, "wrong_answer")
    # So the numeric wrong answers on exercise 5 are still built
    cases = stress.build_cases(seeds, [], control_repeats=0)
    assert any(c.case_id == "dev_math_fractions_g5:wrong_answer:off_by_one:ex5" for c in cases)


def test_labelled_runs_get_their_own_files():
    results, cases = stress.output_paths(False, "baseline")
    assert results.name == "critic_stress_baseline.json"
    assert cases.name == "critic_stress_baseline_cases.jsonl"
    with pytest.raises(SystemExit, match="--label"):
        stress.main(["--label", "Bad Label", "--dry-run"])


async def test_replayed_leak_check_matches_the_live_critic(seeds, plants):
    """The offline replay must add exactly what CriticAgent adds for the
    same model output, or a replayed figure would not describe the critic.
    Runs the real agent with a fake model on the leak plant and compares."""
    from app.agents.pipeline.critic_agent import CriticAgent
    from app.core.llm import ResilientChatModel
    from tests.conftest import FakeChatModel

    case = next(c for c in stress.build_cases(seeds, plants) if c.case_id.endswith("hs_leak_frac_2"))
    seed = seeds[case.seed_id]
    answers = {
        "answers": [
            {"exercise_order": ex.order, "answer": ex.correct_answer, "steps": []}
            for lesson in case.lessons for ex in lesson.exercises
        ]
    }
    clean = json.dumps({"approved": True, "issues": []})

    def make():
        model = ResilientChatModel(FakeChatModel([json.dumps(answers), clean]), backoff_base_s=0.001)
        return CriticAgent(model=model), None

    live = await stress.run_case(case, seed, make, "fake")
    recorded = {**live, "approved": True, "issues": []}
    replayed = stress.replay_leak_check([recorded], {case.case_id: case})[0]
    assert replayed["issues"] == live["issues"]
    assert replayed["approved"] == live["approved"] is False
    # Both the plant on exercise 2 and the seed's own leak on exercise 5
    assert {i["exercise_order"] for i in live["issues"]} == {2, 5}


# ------------------------------------------- deterministic hard policy (Q19)
def _policy_record(case, issues, approved=False):
    return {
        "case_id": case.case_id, "seed_id": case.seed_id, "subject_type": case.subject_type,
        "approved": approved,
        "issues": [{"exercise_order": o, "issue_type": t, "detail": "x"} for o, t in issues],
    }


def test_deterministic_hard_keeps_flags_and_approves_model_only_issues(seeds, plants):
    """A model flag stays in the record for recall but no longer rejects."""
    case = next(c for c in stress.build_cases(seeds, plants)
                if c.seed_id == "dev_history_ancient_g6" and c.flaw_type == "factual_error")
    record = _policy_record(case, [(case.target_order, "factual_error"), (1, "ambiguous_prompt")])
    replayed = stress.replay_deterministic_hard([record], {case.case_id: case})[0]
    assert replayed["approved"] is True
    assert replayed["issues"] == record["issues"]
    assert record["approved"] is False  # the input is not mutated


def test_deterministic_hard_rejects_a_bare_number_wrong_answer(seeds, plants):
    case = next(c for c in stress.build_cases(seeds, plants)
                if c.operator == "off_by_one")
    record = _policy_record(case, [(case.target_order, "wrong_answer")], approved=True)
    replayed = stress.replay_deterministic_hard([record], {case.case_id: case})[0]
    assert replayed["approved"] is False


def test_deterministic_hard_leaves_a_worded_answer_to_the_model(seeds, plants):
    """The guard does not decide worked or worded answers, so a wrong_answer
    there is the model's opinion and stays advisory."""
    case = next(c for c in stress.build_cases(seeds, plants) if c.operator == "authored_conceptual")
    record = _policy_record(case, [(case.target_order, "wrong_answer")])
    assert stress.replay_deterministic_hard([record], {case.case_id: case})[0]["approved"] is True


def test_deterministic_hard_rejects_a_leak_the_record_missed(seeds, plants):
    case = next(c for c in stress.build_cases(seeds, plants) if c.case_id.endswith("hs_leak_frac_2"))
    record = _policy_record(case, [], approved=True)
    assert stress.replay_deterministic_hard([record], {case.case_id: case})[0]["approved"] is False
