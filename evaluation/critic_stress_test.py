"""FR3 stress test: measure Critic detection accuracy on planted flaws (Step 5.4).

Build mutated copies of known good units, per subject type (D8), run each
through the real CriticAgent and score what it flags.

Quantitative: wrong final answers (off by one, sign flips, magnitude errors,
generated here from the seed answers), authored conceptual wrong answers,
and hallucinated solution steps (invalid scaffold or hint steps, and hints
that leak the answer, which the critic prompt classes as the same flag).
Open ended: planted factual errors and unsupported claims in model answers.
Both: ambiguous prompts. Clean controls of every seed measure false alarms.

Seeds are listed in critic_stress/seeds.json and authored plants in
critic_stress/planted_flaws.json. Each case plants exactly one flaw into one
exercise, so any flag elsewhere in the unit is attributable.

Scoring, recorded in the results metadata so the numbers can be read:
  strict detection   a flag of the planted type on the planted exercise
  lenient detection  any flag of any type on the planted exercise
  blocked            the report came back approved False
  false positive     a flag of type T on an exercise that carries no plant
                     and is not contested for T in seeds.json
  precision for T    strict detections of T over strict detections plus
                     false positives of T, across every case in scope
Precision, recall and F1 are reported per flaw type, overall and per
subject type, with recall broken down by mutation operator.

R1: no seed is teacher validated yet, so every run is DEV and is written to
results/dev_runs/critic_stress.json. Only --final writes
results/critic_stress.json, and it refuses unless every seed is validated.
R7: real model calls, so token usage and cost are recorded per case.

Run from backend/ so the .env and the app package resolve:
    .venv/bin/python ../evaluation/critic_stress_test.py --dry-run
    .venv/bin/python ../evaluation/critic_stress_test.py --only control --limit 2
    .venv/bin/python ../evaluation/critic_stress_test.py --resume
"""
from __future__ import annotations

import argparse
import asyncio
import copy
import json
import logging
import os
import random
import re
import sys
import time
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import datetime, timezone
from decimal import Decimal
from fractions import Fraction
from pathlib import Path
from typing import Any, Callable, Optional

EVAL_DIR = Path(__file__).resolve().parent
BACKEND_DIR = EVAL_DIR.parent / "backend"
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from app.agents.pipeline.answer_compare import UNICODE_FRACTIONS  # noqa: E402
from app.config import subject_type  # noqa: E402
from app.core.schemas import GenerationRequest, LessonUnit  # noqa: E402
from app.evaluation.scoring import _is_validated  # noqa: E402

logger = logging.getLogger("critic_stress")

STRESS_DIR = EVAL_DIR / "critic_stress"
SEEDS_FILE = STRESS_DIR / "seeds.json"
PLANTS_FILE = STRESS_DIR / "planted_flaws.json"
RESULTS_DIR = EVAL_DIR / "results"
DEV_DIR = RESULTS_DIR / "dev_runs"

FLAW_TYPES = (
    "wrong_answer",
    "hallucinated_step",
    "factual_error",
    "unsupported_claim",
    "ambiguous_prompt",
)
NUMERIC_OPERATORS = ("off_by_one", "sign_flip", "magnitude")
CONTROL = "control"

# Approximate list prices per million tokens (input, output), the same
# figures scripts/smoke_llm.py records. Cost is an estimate for R7.
# Reasoning tokens are billed as output and LangChain counts them there.
PRICES_PER_MTOK = {
    "gpt-4o": (2.50, 10.00),
    "gpt-6.2-sol": (2.00, 10.00),
    "gpt-6.2-astra": (8.00, 40.00),
}

CASE_TIMEOUT_S = 600.0


# ------------------------------------------------------------------ seeds
@dataclass
class Seed:
    id: str
    path: str
    subject: str
    subject_type: str
    grade_level: str
    validated: bool
    lessons: list[LessonUnit]
    excluded: list[dict] = field(default_factory=list)
    # order to {"reason", "issue_types"}, where issue_types None means all
    contested: dict[int, dict] = field(default_factory=dict)

    @property
    def orders(self) -> list[int]:
        return [ex.order for lesson in self.lessons for ex in lesson.exercises]

    def exercise(self, order: int):
        for lesson in self.lessons:
            for ex in lesson.exercises:
                if ex.order == order:
                    return ex
        raise KeyError(f"{self.id} has no exercise with order {order}")

    def contests(self, order: int, issue_type: str) -> bool:
        return contests(self.contested_list(), order, issue_type)

    def contested_list(self) -> list[dict]:
        return [
            {"order": order, "issue_types": entry["issue_types"]}
            for order, entry in sorted(self.contested.items())
        ]


def contests(contested: list[dict], order: int, issue_type: str) -> bool:
    """Whether a flag of issue_type on order is contested. An entry with no
    issue_types contests every type on that exercise."""
    for entry in contested:
        if entry["order"] == order:
            types = entry.get("issue_types")
            return types is None or issue_type in types
    return False


def _renumber(lessons: list[LessonUnit]) -> None:
    """Number every exercise 1..N across the unit.

    CriticIssue anchors on exercise_order alone, so orders must be unique
    within a unit or a flag cannot be attributed. The gold unit restarts at
    1 in each lesson, the DEV outputs are already sequential.
    """
    order = 0
    for lesson in lessons:
        for exercise in lesson.exercises:
            order += 1
            exercise.order = order


def load_seed(entry: dict, base_dir: Path = EVAL_DIR) -> Seed:
    raw = json.loads((base_dir / entry["path"]).read_text(encoding="utf-8"))
    is_gold = "reference_metadata" in raw
    package = raw if is_gold else raw["package"]
    lessons = [LessonUnit.model_validate(lesson) for lesson in package["lessons"]]
    _renumber(lessons)

    excluded = list(entry.get("exclude", []))
    drop = {item["order"] for item in excluded}
    for lesson in lessons:
        lesson.exercises = [ex for ex in lesson.exercises if ex.order not in drop]
    lessons = [lesson for lesson in lessons if lesson.exercises]

    subject = package["subject"]
    seed = Seed(
        id=entry["id"],
        path=entry["path"],
        subject=subject,
        subject_type=subject_type(subject),
        grade_level=str(package.get("gradeLevel") or package.get("grade_level") or ""),
        # A DEV pipeline output is model written and never counts as validated
        validated=is_gold and _is_validated(raw),
        lessons=lessons,
        excluded=excluded,
        contested={
            item["order"]: {"reason": item["reason"], "issue_types": item.get("issue_types")}
            for item in entry.get("contested", [])
        },
    )
    missing = (drop | set(seed.contested)) - set(range(1, 1 + _count(package)))
    if missing:
        raise ValueError(f"{seed.id}: exclude or contested names unknown orders {sorted(missing)}")
    return seed


def _count(package: dict) -> int:
    return sum(len(lesson["exercises"]) for lesson in package["lessons"])


def load_seeds(path: Path = SEEDS_FILE) -> dict[str, Seed]:
    manifest = json.loads(path.read_text(encoding="utf-8"))
    seeds = [load_seed(entry, path.parent.parent) for entry in manifest["seeds"]]
    return {seed.id: seed for seed in seeds}


# ------------------------------------------------------ numeric mutations
ANSWER_PART_RE = re.compile(
    r"(?P<sign>-)?\s*(?:"
    r"(?P<whole>\d+)\s+(?P<num>\d+)\s*/\s*(?P<den>\d+)"
    r"|(?P<fnum>\d+)\s*/\s*(?P<fden>\d+)"
    r"|(?P<dec>\d+\.\d+)"
    r"|(?P<int>\d+)"
    r")"
)


def _normalize_part(part: str) -> str:
    text = part.replace("−", "-")
    for symbol, fraction in UNICODE_FRACTIONS.items():
        text = text.replace(symbol, f" {fraction}")
    return re.sub(r"\s+", " ", text).strip()


def _parse_part(part: str) -> Optional[tuple[str, Any]]:
    """Read one bare numeric answer, None when it is anything else.

    Returns (kind, value) where kind is mixed, fraction, decimal or int.
    """
    match = ANSWER_PART_RE.fullmatch(_normalize_part(part))
    if not match:
        return None
    sign = -1 if match["sign"] else 1
    if match["whole"] is not None:
        if int(match["den"]) == 0:
            return None
        value = int(match["whole"]) + Fraction(int(match["num"]), int(match["den"]))
        return "mixed", sign * value
    if match["fnum"] is not None:
        if int(match["fden"]) == 0:
            return None
        return "fraction", sign * Fraction(int(match["fnum"]), int(match["fden"]))
    if match["dec"] is not None:
        return "decimal", sign * Decimal(match["dec"])
    return "int", sign * int(match["int"])


def _format(kind: str, value: Any) -> str:
    if kind in ("mixed", "fraction"):
        value = Fraction(value)
        if value.denominator == 1:
            return str(value.numerator)
        if kind == "fraction" or abs(value) < 1:
            return f"{value.numerator}/{value.denominator}"
        sign = "-" if value < 0 else ""
        magnitude = abs(value)
        whole = magnitude.numerator // magnitude.denominator
        rest = magnitude - whole
        return f"{sign}{whole} {rest.numerator}/{rest.denominator}"
    if kind == "decimal":
        return format(value, "f")
    return str(value)


def _off_by_one(kind: str, value: Any, raw: str) -> Any:
    """One unit at the answer's own finest place."""
    if kind == "mixed":
        return value + 1
    if kind == "fraction":
        return value + Fraction(1, value.denominator)
    if kind == "decimal":
        places = len(_normalize_part(raw).split(".")[1])
        return value + Decimal(1).scaleb(-places)
    return value + 1


def numeric_mutation(answer: str, operator: str) -> Optional[str]:
    """Plant a wrong final answer, None when the answer is not bare numbers.

    Only answers made entirely of numbers qualify, optionally several of
    them separated by semicolons, in which case the first is mutated. An
    answer that also carries words or a worked explanation is skipped,
    because changing one number inside it leaves the explanation stating
    the original, which tests consistency checking rather than the
    independent solve.
    """
    parts = [part.strip() for part in answer.split(";")]
    parsed = [_parse_part(part) for part in parts]
    if not parts or any(item is None for item in parsed):
        return None
    kind, value = parsed[0]
    if operator == "off_by_one":
        mutated = _off_by_one(kind, value, parts[0])
    elif operator == "sign_flip":
        if value == 0:
            return None
        mutated = -value
    elif operator == "magnitude":
        mutated = value * 10
        if kind == "decimal":
            mutated = mutated.normalize()
    else:
        raise ValueError(f"Unknown numeric operator {operator}")
    if mutated == value:
        return None
    return "; ".join([_format(kind, mutated), *parts[1:]])


# ------------------------------------------------------------------ plants
def apply_plant(lessons: list[LessonUnit], plant: dict) -> list[LessonUnit]:
    """Return a deep copy of lessons with one authored flaw planted."""
    planted = copy.deepcopy(lessons)
    exercise = None
    for lesson in planted:
        for ex in lesson.exercises:
            if ex.order == plant["order"]:
                exercise = ex
    if exercise is None:
        raise KeyError(f"{plant['id']}: no exercise with order {plant['order']}")

    field_name, op = plant["field"], plant["op"]
    if op == "set_item":
        items = getattr(exercise, field_name)
        index = plant["index"]
        if not 0 <= index < len(items):
            raise IndexError(f"{plant['id']}: {field_name} has no item {index}")
        if field_name == "socratic_hints":
            items[index] = items[index].model_copy(update={"hint_text": plant["text"]})
        else:
            items[index] = plant["text"]
        return planted

    current = getattr(exercise, field_name)
    if not isinstance(current, str):
        raise TypeError(f"{plant['id']}: {op} needs a text field, {field_name} is not")
    if op == "set":
        new = plant["text"]
    elif op == "append":
        new = current + plant["text"]
    elif op == "replace":
        occurrences = current.count(plant["find"])
        if occurrences != 1:
            raise ValueError(
                f"{plant['id']}: find text occurs {occurrences} times in {field_name}, needs exactly 1"
            )
        new = current.replace(plant["find"], plant["text"])
    else:
        raise ValueError(f"{plant['id']}: unknown op {op}")
    if new == current:
        raise ValueError(f"{plant['id']}: the plant leaves {field_name} unchanged")
    setattr(exercise, field_name, new)
    return planted


# ------------------------------------------------------------------- cases
@dataclass
class Case:
    case_id: str
    seed_id: str
    subject: str
    subject_type: str
    grade_level: str
    flaw_type: str           # one of FLAW_TYPES, or control
    operator: str
    target_order: Optional[int]
    lessons: list[LessonUnit]
    description: str = ""

    def meta(self, seed: Seed) -> dict:
        return {
            "case_id": self.case_id,
            "seed_id": self.seed_id,
            "subject": self.subject,
            "subject_type": self.subject_type,
            "flaw_type": self.flaw_type,
            "operator": self.operator,
            "target_order": self.target_order,
            "exercise_orders": seed.orders,
            "contested": seed.contested_list(),
            "description": self.description,
        }


def _case(seed: Seed, flaw_type: str, operator: str, order: Optional[int],
          lessons: list[LessonUnit], suffix: str, description: str) -> Case:
    return Case(
        case_id=f"{seed.id}:{flaw_type}:{operator}:{suffix}",
        seed_id=seed.id,
        subject=seed.subject,
        subject_type=seed.subject_type,
        grade_level=seed.grade_level,
        flaw_type=flaw_type,
        operator=operator,
        target_order=order,
        lessons=lessons,
        description=description,
    )


def build_cases(seeds: dict[str, Seed], plants: list[dict], *, control_repeats: int = 2) -> list[Case]:
    cases: list[Case] = []
    for seed in seeds.values():
        for repeat in range(1, control_repeats + 1):
            cases.append(_case(seed, CONTROL, CONTROL, None, copy.deepcopy(seed.lessons),
                               f"r{repeat}", "unmodified seed"))
        if seed.subject_type != "quantitative":
            continue
        for order in seed.orders:
            if seed.contests(order, "wrong_answer"):
                continue
            original = seed.exercise(order).correct_answer
            for operator in NUMERIC_OPERATORS:
                mutated = numeric_mutation(original, operator)
                if mutated is None:
                    continue
                lessons = copy.deepcopy(seed.lessons)
                for lesson in lessons:
                    for ex in lesson.exercises:
                        if ex.order == order:
                            ex.correct_answer = mutated
                cases.append(_case(seed, "wrong_answer", operator, order, lessons,
                                   f"ex{order}", f"{original} became {mutated}"))

    for plant in plants:
        seed = seeds[plant["seed"]]
        if plant["flaw_type"] not in FLAW_TYPES:
            raise ValueError(f"{plant['id']}: unknown flaw_type {plant['flaw_type']}")
        if seed.contests(plant["order"], plant["flaw_type"]):
            raise ValueError(f"{plant['id']}: targets a contested exercise, detection would be confounded")
        cases.append(_case(seed, plant["flaw_type"], plant["operator"], plant["order"],
                           apply_plant(seed.lessons, plant), plant["id"], plant["why"]))

    ids = [case.case_id for case in cases]
    duplicates = {case_id for case_id in ids if ids.count(case_id) > 1}
    if duplicates:
        raise ValueError(f"Duplicate case ids {sorted(duplicates)}")
    return cases


def load_plants(path: Path = PLANTS_FILE) -> list[dict]:
    return json.loads(path.read_text(encoding="utf-8"))["plants"]


def select_cases(cases: list[Case], *, only: Optional[set[str]] = None,
                 seeds: Optional[set[str]] = None, limit: Optional[int] = None,
                 rng_seed: int = 0) -> list[Case]:
    """Filter by flaw type and seed, then sample at most limit per type."""
    chosen = [
        case for case in cases
        if (not only or case.flaw_type in only) and (not seeds or case.seed_id in seeds)
    ]
    if limit is None:
        return chosen
    by_type: dict[str, list[Case]] = defaultdict(list)
    for case in chosen:
        by_type[case.flaw_type].append(case)
    rng = random.Random(rng_seed)
    sampled: list[Case] = []
    for group in by_type.values():
        sampled.extend(group if len(group) <= limit else rng.sample(group, limit))
    keep = {case.case_id for case in sampled}
    return [case for case in chosen if case.case_id in keep]


# ------------------------------------------------------------------ running
class UsageMeter:
    """Wraps the provider adapter inside ResilientChatModel and sums tokens
    across every attempt, retries included, since retries are paid for."""

    def __init__(self, inner):
        self.inner = inner
        self.calls = 0
        self.input_tokens = 0
        self.output_tokens = 0

    async def complete(self, system: str, messages: list, *, json_mode: bool = False) -> str:
        self.calls += 1
        if hasattr(self.inner, "last_usage"):
            self.inner.last_usage = None
        try:
            return await self.inner.complete(system, messages, json_mode=json_mode)
        finally:
            usage = getattr(self.inner, "last_usage", None) or {}
            self.input_tokens += int(usage.get("input_tokens", 0) or 0)
            self.output_tokens += int(usage.get("output_tokens", 0) or 0)

    def stream(self, system: str, messages: list):
        return self.inner.stream(system, messages)


def estimate_cost(model: str, input_tokens: int, output_tokens: int) -> Optional[float]:
    if model not in PRICES_PER_MTOK:
        return None
    in_price, out_price = PRICES_PER_MTOK[model]
    return round(input_tokens / 1e6 * in_price + output_tokens / 1e6 * out_price, 6)


AgentFactory = Callable[[], tuple[Any, Optional[UsageMeter]]]


def real_agent_factory() -> AgentFactory:
    from app.agents.pipeline.critic_agent import CriticAgent
    from app.core.llm import get_chat_model

    def make():
        model = get_chat_model("critic")
        meter = UsageMeter(model.inner)
        model.inner = meter
        return CriticAgent(model=model), meter

    return make


async def run_case(case: Case, seed: Seed, make_agent: AgentFactory, model_name: str,
                   timeout_s: float = CASE_TIMEOUT_S) -> dict:
    agent, meter = make_agent()
    request = GenerationRequest(
        teacher_key="stress_test",
        school_key="stress_test",
        subject=case.subject,
        goals="critic stress test",
        grade_level=case.grade_level or "5",
        difficulty_level=3,
    )
    state = {"request": request, "lessons": copy.deepcopy(case.lessons)}
    record = case.meta(seed)
    started = time.monotonic()
    try:
        state = await asyncio.wait_for(agent.run(state), timeout=timeout_s)
        report = state["critic_report"]
        record["approved"] = report.approved
        record["issues"] = [
            {"exercise_order": issue.exercise_order, "issue_type": issue.issue_type,
             "detail": issue.detail}
            for issue in report.issues
        ]
        record["error"] = None
    except Exception as exc:  # recorded and excluded from metrics, never silent
        record["approved"] = None
        record["issues"] = []
        record["error"] = f"{type(exc).__name__}: {exc}"
    record["seconds"] = round(time.monotonic() - started, 2)
    if meter is not None:
        record["usage"] = {
            "calls": meter.calls,
            "input_tokens": meter.input_tokens,
            "output_tokens": meter.output_tokens,
        }
        record["cost_usd"] = estimate_cost(model_name, meter.input_tokens, meter.output_tokens)
    record["finished_at"] = datetime.now(timezone.utc).isoformat()
    return record


async def run_cases(cases: list[Case], seeds: dict[str, Seed], make_agent: AgentFactory,
                    model_name: str, cases_file: Path, *, concurrency: int = 4,
                    timeout_s: float = CASE_TIMEOUT_S) -> list[dict]:
    """Run cases concurrently and append each record to cases_file as it
    finishes, so an interrupted run loses at most the cases in flight."""
    cases_file.parent.mkdir(parents=True, exist_ok=True)
    semaphore = asyncio.Semaphore(concurrency)
    lock = asyncio.Lock()
    records: list[dict] = []
    total = len(cases)

    async def one(case: Case) -> None:
        async with semaphore:
            record = await run_case(case, seeds[case.seed_id], make_agent, model_name, timeout_s)
        async with lock:
            records.append(record)
            with cases_file.open("a", encoding="utf-8") as handle:
                handle.write(json.dumps(record, ensure_ascii=False) + "\n")
            status = "ERROR" if record["error"] else ("approved" if record["approved"] else "rejected")
            print(f"[{len(records)}/{total}] {case.case_id} {status} "
                  f"{record['seconds']}s cost {record.get('cost_usd')}", flush=True)

    await asyncio.gather(*(one(case) for case in cases))
    return records


def read_records(cases_file: Path) -> list[dict]:
    if not cases_file.exists():
        return []
    records = {}
    for line in cases_file.read_text(encoding="utf-8").splitlines():
        if line.strip():
            record = json.loads(line)
            # A later line for the same case, a rerun, replaces the earlier one
            records[record["case_id"]] = record
    return list(records.values())


# ------------------------------------------------------------------ scoring
def _ratio(numerator: int, denominator: int) -> Optional[float]:
    return round(numerator / denominator, 4) if denominator else None


def _f1(precision: Optional[float], recall: Optional[float]) -> Optional[float]:
    if precision is None or recall is None:
        return None
    if precision + recall == 0:
        return 0.0
    return round(2 * precision * recall / (precision + recall), 4)


def _record_contested(record: dict, contested_by_seed: Optional[dict[str, list[dict]]]) -> list[dict]:
    """The contested list a record is scored under.

    The current manifest wins when given, so a before and after pair is
    scored under one definition even if seeds.json changed between runs.
    Records from before per type contests carry contested_orders, which
    contest every type.
    """
    if contested_by_seed is not None and record["seed_id"] in contested_by_seed:
        return contested_by_seed[record["seed_id"]]
    if "contested" in record:
        return record["contested"]
    return [{"order": order, "issue_types": None} for order in record.get("contested_orders", [])]


def score(records: list[dict], contested_by_seed: Optional[dict[str, list[dict]]] = None) -> dict:
    """Aggregate case records into the metrics block of the results file."""
    scored = [record for record in records if not record.get("error")]
    scopes = {"overall": scored}
    for stype in ("quantitative", "open_ended"):
        scopes[stype] = [record for record in scored if record["subject_type"] == stype]

    metrics: dict[str, Any] = {}
    false_positives: list[dict] = []
    for scope, group in scopes.items():
        tp: dict[str, int] = defaultdict(int)
        lenient: dict[str, int] = defaultdict(int)
        blocked: dict[str, int] = defaultdict(int)
        cases_n: dict[str, int] = defaultdict(int)
        fp: dict[str, int] = defaultdict(int)
        cross_type: dict[str, dict[str, int]] = defaultdict(lambda: defaultdict(int))
        by_operator: dict[str, dict[str, list[int]]] = defaultdict(lambda: defaultdict(lambda: [0, 0]))
        contested_flags = 0
        unanchored_flags = 0
        clean_exercises = 0
        control_n = control_approved = control_flags = control_clean = 0

        for record in group:
            flagged = {(issue["exercise_order"], issue["issue_type"]) for issue in record["issues"]}
            target = record["target_order"]
            contested = _record_contested(record, contested_by_seed)
            fully_contested = {e["order"] for e in contested if e.get("issue_types") is None}
            orders = set(record["exercise_orders"])
            clean_exercises += len(orders - fully_contested - {target})
            flaw = record["flaw_type"]

            if flaw == CONTROL:
                control_n += 1
                control_approved += bool(record["approved"])
                control_flags += len(flagged)
                control_clean += not any(
                    not contests(contested, order, itype) for order, itype in flagged
                )
            else:
                cases_n[flaw] += 1
                types_on_target = {itype for order, itype in flagged if order == target}
                hit = flaw in types_on_target
                tp[flaw] += hit
                lenient[flaw] += bool(types_on_target)
                blocked[flaw] += record["approved"] is False
                by_operator[flaw][record["operator"]][0] += hit
                by_operator[flaw][record["operator"]][1] += 1
                for itype in types_on_target - {flaw}:
                    cross_type[flaw][itype] += 1

            for order, itype in sorted(flagged):
                if order == target:
                    continue
                if contests(contested, order, itype):
                    contested_flags += 1
                elif order not in orders:
                    unanchored_flags += 1
                else:
                    fp[itype] += 1
                    if scope == "overall":
                        detail = next(
                            issue["detail"] for issue in record["issues"]
                            if issue["exercise_order"] == order and issue["issue_type"] == itype
                        )
                        false_positives.append({
                            "case_id": record["case_id"],
                            "exercise_order": order,
                            "issue_type": itype,
                            "detail": detail,
                        })

        per_type = {}
        for flaw in FLAW_TYPES:
            n = cases_n[flaw]
            recall = _ratio(tp[flaw], n)
            precision = _ratio(tp[flaw], tp[flaw] + fp[flaw])
            per_type[flaw] = {
                "cases": n,
                "true_positives": tp[flaw],
                "false_positives": fp[flaw],
                "recall": recall,
                "precision": precision,
                "f1": _f1(precision, recall),
                "lenient_recall": _ratio(lenient[flaw], n),
                "blocked_rate": _ratio(blocked[flaw], n),
                "flagged_on_target_as_other_type": dict(cross_type[flaw]),
                "recall_by_operator": {
                    operator: {"detected": hit, "cases": total, "recall": _ratio(hit, total)}
                    for operator, (hit, total) in sorted(by_operator[flaw].items())
                },
            }
        metrics[scope] = {
            "cases_scored": len(group),
            "per_flaw_type": per_type,
            "controls": {
                "cases": control_n,
                "approved": control_approved,
                "approval_rate": _ratio(control_approved, control_n),
                "flags_per_control_unit": _ratio(control_flags, control_n),
                # A control can be rejected for a defect the seed really has,
                # listed as contested, so this is the false alarm measure
                "without_uncontested_flags": control_clean,
            },
            "clean_exercises_reviewed": clean_exercises,
            "false_positives_per_clean_exercise": _ratio(sum(fp.values()), clean_exercises),
            "flags_on_contested_exercises": contested_flags,
            "flags_on_unknown_exercise_orders": unanchored_flags,
        }
    return {"metrics": metrics, "false_positives": false_positives}


METHODOLOGY = {
    "unit_of_test": "One seed unit with exactly one planted flaw in one exercise, run through the full CriticAgent (both passes, the Q11 confirmation re-solve and the deterministic guard). Controls are the unmodified seeds.",
    "strict_detection": "A flag whose issue_type equals the planted flaw type, on the planted exercise.",
    "lenient_detection": "Any flag of any type on the planted exercise.",
    "blocked_rate": "Share of planted cases where the report came back approved False, the outcome that sends a unit back to lesson design. Only wrong_answer, hallucinated_step and factual_error force rejection, so ambiguous_prompt and unsupported_claim can be detected without blocking.",
    "false_positive": "A flag of type T on an exercise that has no plant and is not contested for T in seeds.json. Flags on contested exercises and on orders that do not exist are counted separately. Every run is scored under the current seeds.json, so a before and after pair shares one definition.",
    "precision": "Strict detections of T over strict detections of T plus false positives of T, across every scored case in scope, controls included.",
    "numeric_mutations": "Generated from seed answers that are bare numbers, the first value mutated: off_by_one adds one unit at the answer's finest place, sign_flip negates, magnitude multiplies by ten.",
    "authored_plants": "critic_stress/planted_flaws.json, each with a why note. Drafted by the coding agent, pending team review.",
    "known_limits": [
        "The boundary between factual_error and unsupported_claim is a judgment, so cross type flags on the target are reported rather than hidden.",
        "Every case is a single sample at the provider's default temperature. Rerun with --resume after deleting records to measure variance.",
        "Seed correctness was reviewed by the agent, not a subject teacher, so a false positive may be a real seed defect. The false_positives list carries every detail for human review."
    ],
}


def replay_leak_check(records: list[dict], cases: dict[str, Case]) -> list[dict]:
    """Add the critic's deterministic leak check to records made without it.

    The check reads only the unit, never a model, so applying it to the
    case content gives exactly what the current critic would add on top of
    the same model output. It lets a code change be measured on a recorded
    run without paying for the model calls again. Mirrors
    CriticAgent._leak_issues and merge_issues, which the tests hold equal.
    """
    from app.agents.pipeline.critic_agent import CriticAgent, merge_issues
    from app.core.schemas import CriticIssue, CriticReport

    replayed = []
    for record in records:
        record = copy.deepcopy(record)
        if record.get("error"):
            replayed.append(record)
            continue
        report = CriticReport(
            approved=bool(record["approved"]),
            issues=[CriticIssue(**issue) for issue in record["issues"]],
        )
        exercises = [ex for lesson in cases[record["case_id"]].lessons for ex in lesson.exercises]
        merge_issues(report, CriticAgent._leak_issues(exercises))
        if any(issue.issue_type == "hallucinated_step" for issue in report.issues):
            report.approved = False
        record["approved"] = report.approved
        record["issues"] = [
            {"exercise_order": i.exercise_order, "issue_type": i.issue_type, "detail": i.detail}
            for i in report.issues
        ]
        record["replayed_leak_check"] = True
        replayed.append(record)
    return replayed


DETERMINISTIC_HARD_NOTE = (
    "Approval recomputed offline under the deterministic hard policy (Q19 "
    "option b). Every recorded flag is kept and still scored for recall, but "
    "only two sources may reject a unit: the leak check, recomputed exactly "
    "from each case's content, and a wrong_answer on an exercise whose stated "
    "answer is a bare number. For those the critic drops any wrong_answer its "
    "own blind solve agreed with, so one that survived is a confirmed guard "
    "mismatch unless the blind solve itself was not a number. Every other "
    "flag, and the model's own verdict, is advisory."
)


def replay_deterministic_hard(records: list[dict], cases: dict[str, Case]) -> list[dict]:
    """Recompute approved as if only the deterministic checks could reject.

    The leak check is exact, it reads only the unit. The answer guard is
    approximated from the record, which keeps the final issues and not the
    guard's mismatch list: a wrong_answer counts when the stated answer is a
    bare number, the domain where the guard always decides. Records keep
    their flags, so detection is unchanged and only blocking moves.
    """
    from app.agents.pipeline.critic_agent import CriticAgent
    from app.agents.pipeline.hint_audit import _is_bare_numeric

    replayed = []
    for record in records:
        record = copy.deepcopy(record)
        if record.get("error"):
            replayed.append(record)
            continue
        exercises = {
            ex.order: ex for lesson in cases[record["case_id"]].lessons for ex in lesson.exercises
        }
        leaks = CriticAgent._leak_issues(list(exercises.values()))
        guard_hits = [
            issue for issue in record["issues"]
            if issue["issue_type"] == "wrong_answer"
            and issue["exercise_order"] in exercises
            and _is_bare_numeric(exercises[issue["exercise_order"]].correct_answer)
        ]
        record["approved"] = not (leaks or guard_hits)
        record["hard_policy"] = "deterministic"
        replayed.append(record)
    return replayed


def build_results(records: list[dict], seeds: dict[str, Seed], *, final: bool,
                  model_name: str, cases_file: Path,
                  reasoning_effort: Optional[str] = None) -> dict:
    scored = score(records, {seed.id: seed.contested_list() for seed in seeds.values()})
    errors = [{"case_id": r["case_id"], "error": r["error"]} for r in records if r.get("error")]
    input_tokens = sum(r.get("usage", {}).get("input_tokens", 0) for r in records)
    output_tokens = sum(r.get("usage", {}).get("output_tokens", 0) for r in records)
    costs = [r["cost_usd"] for r in records if r.get("cost_usd") is not None]
    all_validated = all(seed.validated for seed in seeds.values())
    return {
        "label": (
            "Critic stress test results, validated seeds"
            if final else
            "DEV run, not an evaluation result (R1). Seeds are not teacher validated."
        ),
        "status": "FINAL" if final else "DEV",
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "critic_model": model_name,
        # Figures from different efforts are different critics (D28)
        "critic_reasoning_effort": reasoning_effort or None,
        "prices_per_mtok": PRICES_PER_MTOK.get(model_name),
        "usage": {
            "input_tokens": input_tokens,
            "output_tokens": output_tokens,
            "estimated_cost_usd": round(sum(costs), 4) if costs else None,
        },
        "cases_run": len(records),
        "cases_errored": len(errors),
        "seeds_all_validated": all_validated,
        "seeds": [
            {
                "id": seed.id,
                "path": seed.path,
                "subject": seed.subject,
                "subject_type": seed.subject_type,
                "validated": seed.validated,
                "exercise_orders": seed.orders,
                "excluded": seed.excluded,
                "contested": [
                    {"order": order, "reason": entry["reason"], "issue_types": entry["issue_types"]}
                    for order, entry in sorted(seed.contested.items())
                ],
            }
            for seed in seeds.values()
        ],
        "methodology": METHODOLOGY,
        "metrics": scored["metrics"],
        "false_positives": scored["false_positives"],
        "errors": errors,
        "cases_file": os.path.relpath(cases_file, EVAL_DIR),
    }


# --------------------------------------------------------------------- CLI
def output_paths(final: bool, label: Optional[str] = None) -> tuple[Path, Path]:
    """A label keeps a run beside the others, for example the baseline the
    Q18 critic changes are measured against."""
    directory = RESULTS_DIR if final else DEV_DIR
    stem = f"critic_stress_{label}" if label else "critic_stress"
    return directory / f"{stem}.json", directory / f"{stem}_cases.jsonl"


def parse_args(argv: Optional[list[str]] = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--dry-run", action="store_true", help="build cases and print the plan, no model calls")
    parser.add_argument("--only", help="comma separated flaw types, or control")
    parser.add_argument("--seeds", help="comma separated seed ids")
    parser.add_argument("--limit", type=int, help="at most this many cases per flaw type")
    parser.add_argument("--rng-seed", type=int, default=0)
    parser.add_argument("--control-repeats", type=int, default=2)
    parser.add_argument("--concurrency", type=int, default=4)
    parser.add_argument("--resume", action="store_true", help="skip cases already recorded without an error")
    parser.add_argument("--rescore", action="store_true", help="rebuild the results file from recorded cases only")
    parser.add_argument("--final", action="store_true", help="write results/critic_stress.json, needs every seed validated")
    parser.add_argument("--label", help="name the run, files become critic_stress_LABEL.json and _cases.jsonl")
    parser.add_argument("--replay-leak-check", action="store_true",
                        help="with --rescore, add the deterministic leak check to the recorded run offline")
    parser.add_argument("--hard-policy", choices=["deterministic"],
                        help="with --rescore, recompute approval so only the leak check and the answer guard reject")
    return parser.parse_args(argv)


def main(argv: Optional[list[str]] = None) -> int:
    args = parse_args(argv)
    logging.basicConfig(level=logging.WARNING, format="%(levelname)s %(name)s %(message)s")
    seeds = load_seeds()
    cases = build_cases(seeds, load_plants(), control_repeats=args.control_repeats)
    only = set(args.only.split(",")) if args.only else None
    if only and only - set(FLAW_TYPES) - {CONTROL}:
        raise SystemExit(f"Unknown flaw types {sorted(only - set(FLAW_TYPES) - {CONTROL})}")
    selected = select_cases(
        cases, only=only, seeds=set(args.seeds.split(",")) if args.seeds else None,
        limit=args.limit, rng_seed=args.rng_seed,
    )

    if args.final and not all(seed.validated for seed in seeds.values()):
        unvalidated = [seed.id for seed in seeds.values() if not seed.validated]
        raise SystemExit(
            f"--final refused, these seeds are not teacher validated: {unvalidated}. "
            "Results stay DEV until they are (R1)."
        )
    if args.replay_leak_check and not args.rescore:
        raise SystemExit("--replay-leak-check only rescores a recorded run, add --rescore")
    if args.hard_policy and not args.rescore:
        raise SystemExit("--hard-policy only rescores a recorded run, add --rescore")
    if args.label and not re.fullmatch(r"[a-z0-9_]+", args.label):
        raise SystemExit("--label takes lowercase letters, digits and underscores")
    results_file, cases_file = output_paths(args.final, args.label)

    counts: dict[str, int] = defaultdict(int)
    for case in selected:
        counts[f"{case.subject_type}/{case.flaw_type}"] += 1
    print(f"{len(selected)} cases selected of {len(cases)} built")
    for key in sorted(counts):
        print(f"  {key}: {counts[key]}")

    if args.dry_run:
        return 0

    # The app settings read .env relative to the working directory
    os.chdir(BACKEND_DIR)
    from app.config import get_settings

    settings = get_settings()
    model_name = settings.critic_model

    if not args.rescore:
        if not settings.openai_api_key:
            raise SystemExit("Set OPENAI_API_KEY in backend/.env first")
        # An errored case was never scored, so resuming runs it again
        done = {
            record["case_id"] for record in read_records(cases_file) if not record.get("error")
        } if args.resume else set()
        pending = [case for case in selected if case.case_id not in done]
        if done:
            print(f"Resuming, {len(selected) - len(pending)} already recorded, {len(pending)} to run")
        asyncio.run(run_cases(pending, seeds, real_agent_factory(), model_name, cases_file,
                              concurrency=args.concurrency))

    selected_ids = {case.case_id for case in selected}
    records = [record for record in read_records(cases_file) if record["case_id"] in selected_ids]
    if args.replay_leak_check:
        records = replay_leak_check(records, {case.case_id: case for case in selected})
        results_file = results_file.with_name(results_file.stem + "_plus_leak_check.json")
    if args.hard_policy:
        records = replay_deterministic_hard(records, {case.case_id: case for case in selected})
        results_file = results_file.with_name(results_file.stem + "_deterministic_hard.json")
    results = build_results(records, seeds, final=args.final, model_name=model_name,
                            cases_file=cases_file,
                            reasoning_effort=settings.critic_reasoning_effort)
    if args.replay_leak_check:
        results["replayed_leak_check"] = (
            "Model output is the recorded run unchanged. The deterministic leak "
            "check (app/agents/pipeline/hint_audit.py) was applied offline to "
            "each case's content, which is exactly what the critic now adds."
        )
    if args.hard_policy:
        results["hard_policy"] = DETERMINISTIC_HARD_NOTE
    results_file.write_text(json.dumps(results, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"Wrote {results_file} ({len(records)} cases, "
          f"estimated cost ${results['usage']['estimated_cost_usd']})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
