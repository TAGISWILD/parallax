"""Schedule paired pilot runs, export blind review, and score complete batches."""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import random
import re
import secrets
import subprocess
import sys
from pathlib import Path
from typing import Any

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[3]))

from tests.benchmarks.parallax.scoring import CARD, Row, actual_tokens, compare

ARMS = {
    "A": ("handoff", "prompt_diff", "human_handoff"),
    "B": ("retrieval", "no_retrieval", "repo_docs"),
}
METRICS = (
    "uncached_input",
    "cached_input",
    "output",
    "distillation",
    "first_correct_tokens",
    "manual_correction_s",
    "publication_review_s",
    "local_cpu_s",
    "wall_s",
    "turns",
)


def digest(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def prepare_arm(run: Row, task: Row, checkout: Path, artifact: Path | None) -> str:
    def git(*args: str) -> str:
        return subprocess.run(
            ["git", "-C", str(checkout), *args],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            check=True,
        ).stdout

    if git("rev-parse", "HEAD").strip() != run["commit"] or task["commit"] != run["commit"]:
        raise ValueError("paired commit mismatch")
    arm = run["arm"]
    if arm == "prompt_diff":
        context = "\n".join(
            (
                "Staged changes",
                git("diff", "--no-ext-diff", "--cached"),
                "Working tree changes",
                git("diff", "--no-ext-diff"),
            )
        )
    elif arm == "no_retrieval":
        context = ""
    elif artifact is not None:
        context = artifact.read_text(encoding="utf-8-sig")
        if not context.strip():
            raise ValueError(f"empty context for {arm}")
    else:
        raise ValueError(f"{arm} requires its prepared handoff, documentation or retrieval output")
    return "\n\n".join(part for part in (task["prompt"], context) if part)


def usage(summary: Row) -> Row:
    """Import one PRISM agent_measure.summarise result; cached input is included in total."""
    total, cached = summary["total_input_processed"], summary["cached_input_tokens"]
    if (
        not all(
            type(n) is int and n >= 0
            for n in (total, cached, summary["output_tokens"], summary["model_turns"])
        )
        or cached > total
        or not summary["model_turns"]
    ):
        raise ValueError("invalid or absent PRISM usage records")
    return {
        "uncached_input": total - cached,
        "cached_input": cached,
        "output": summary["output_tokens"],
        "turns": summary["model_turns"],
        "wall_s": summary["duration_seconds"],
    }


def schedule(tasks: list[Row], stage: str, split: str) -> list[Row]:
    if len(tasks) < 12 or len({t["id"] for t in tasks}) != len(tasks):
        raise ValueError("need at least 12 unique natural tasks")
    if len({t["repository"] for t in tasks}) < 3:
        raise ValueError("need three repositories")
    for task in tasks:
        if not all(
            isinstance(task.get(k), str) and task[k].strip()
            for k in (
                "id",
                "repository",
                "family",
                "size",
                "consent_ref",
                "prompt",
                "verification",
                "expected",
            )
        ):
            raise ValueError("missing task definition or consent reference")
        if not re.fullmatch("[a-f0-9]{40}|[a-f0-9]{64}", task["commit"]):
            raise ValueError("need a full starting commit")
        if task["split"] not in {"development", "heldout"} or any(
            type(task[k]) is not bool for k in ("overlap", "switch")
        ):
            raise ValueError("invalid split or occurrence metadata")
    for key in ("family", "repository"):
        dev = {t[key] for t in tasks if t["split"] == "development"}
        held = {t[key] for t in tasks if t["split"] == "heldout"}
        if not dev or not held or dev & held:
            raise ValueError(f"split leaks or lacks {key}")
    runs = []
    rng = random.Random(CARD["seed"])
    for task in tasks:
        if task["split"] != split:
            continue
        for cache in ("cold", "warm"):
            arms = list(ARMS[stage])
            rng.shuffle(arms)
            for repeat in range(CARD["repeats"]):
                for arm in arms:
                    runs.append(
                        {
                            "id": secrets.token_hex(16),
                            "task": task["id"],
                            "commit": task["commit"],
                            "family": task["family"],
                            "overlap": task["overlap"],
                            "cache": cache,
                            "repeat": repeat,
                            "arm": arm,
                        }
                    )
                arms = arms[1:] + arms[:1]
    return runs


def indexed(rows: list[Row], expected: set[str]) -> dict[str, Row]:
    by_id = {r["id"]: r for r in rows}
    if len(by_id) != len(rows) or set(by_id) != expected:
        raise ValueError("duplicate, missing or unplanned attempt")
    return by_id


def finite_number(value: Any) -> bool:
    return type(value) in (float, int) and math.isfinite(value) and value >= 0


def workload_overlap(workload: Any) -> float:
    if not isinstance(workload, dict):
        raise ValueError("Stage B requires a separate workload estimate")
    overlap = workload.get("overlap")
    source = workload.get("source")
    if (
        not isinstance(overlap, (float, int))
        or isinstance(overlap, bool)
        or not 0 <= overlap <= 1
        or not isinstance(source, str)
        or not source.strip()
    ):
        raise ValueError("workload estimate requires overlap in [0, 1] and a measurement source")
    return float(overlap)


def collect(plan: Row, measurements: list[Row]) -> dict[str, Row]:
    runs = plan["runs"]
    by_id = indexed(measurements, {r["id"] for r in runs})
    for r in runs:
        m = by_id[r["id"]]
        if m["commit"] != r["commit"] or m["status"] not in ("ok", "failed", "timeout"):
            raise ValueError("invalid checkout or attempt status")
        if not all(finite_number(m.get(k)) for k in METRICS):
            raise ValueError("invalid attempt measurements")
        if m["status"] == "ok" and (
            m["wall_s"] > CARD["timeout_s"] or actual_tokens(m) > CARD["token_limit"]
        ):
            raise ValueError("successful attempt exceeded common resource limits")
        if not isinstance(m["review_evidence"], str) or not m["review_evidence"].strip():
            raise ValueError("missing blind review evidence")
    return by_id


def evaluate(plan: Row, measurements: list[Row], reviews: list[Row]) -> Row:
    workload = plan.get("workload")
    overlap = workload_overlap(workload) if plan["stage"] == "B" else 0.0
    results = collect(plan, measurements)
    labels = indexed(reviews, set(results))
    rows = []
    for r in plan["runs"]:
        m, review = results[r["id"]], labels[r["id"]]
        if type(review["verified"]) is not bool or not finite_number(review["first_correct_s"]):
            raise ValueError("invalid blind outcome")
        if review["first_correct_s"] > m["wall_s"]:
            raise ValueError("first correct action exceeds wall time")
        if (
            not all(type(review[k]) is int and review[k] >= 0 for k in ("relevant", "delivered"))
            or review["relevant"] > review["delivered"]
        ):
            raise ValueError("invalid relevance counts")
        if (
            not isinstance(review["harms"], list)
            or any(
                e["severity"] not in ("minor", "major", "critical")
                or not e["decision"]
                or not e["consequence"]
                for e in review["harms"]
            )
            or (review["harms"] and not review["delivered"])
        ):
            raise ValueError("invalid exposure evidence")
        outcome = {
            k: review[k] for k in ("verified", "first_correct_s", "relevant", "delivered", "harms")
        }
        rows.append({**m, **outcome, **r})
    candidate, *baselines = ARMS[plan["stage"]]
    gates = {}
    evidence: Row = {}
    for cache in ("cold", "warm"):
        condition = [r for r in rows if r["cache"] == cache]
        by_key = {(r["task"], r["repeat"], r["arm"]): r for r in condition}
        for baseline in baselines:
            pairs = [
                (r, by_key[r["task"], r["repeat"], baseline])
                for r in condition
                if r["arm"] == candidate
            ]
            key = f"{cache}/{baseline}"
            evidence[key] = {}
            gates[key] = compare(pairs, plan["stage"], overlap, evidence=evidence[key])
    return {
        "scorecard": plan["scorecard"],
        "checks": gates,
        "estimates": evidence,
        "workload": workload,
        "tasks_digest": plan.get("tasks_digest"),
        "passes_statistical_checks": all(all(check.values()) for check in gates.values()),
        "attempts": len(rows),
        "measurements": rows,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    subs = parser.add_subparsers(dest="command", required=True)
    p = subs.add_parser("plan")
    p.add_argument("tasks", type=Path)
    p.add_argument("stage", choices=ARMS)
    p.add_argument("split", choices=["development", "heldout"])
    p.add_argument("--workload", type=Path, help="frozen overlap estimate required for Stage B")
    p = subs.add_parser("usage", help="convert the JSON output of PRISM agent_measure")
    p.add_argument("summary", type=Path)
    p = subs.add_parser("arm", help="render a planned arm in its paired checkout")
    p.add_argument("plan", type=Path)
    p.add_argument("tasks", type=Path)
    p.add_argument("attempt")
    p.add_argument("checkout", type=Path)
    p.add_argument("--artifact", type=Path)
    for name in ("review", "score"):
        p = subs.add_parser(name)
        p.add_argument("plan", type=Path)
        p.add_argument("measurements", type=Path)
        if name == "score":
            p.add_argument("reviews", type=Path)
    args = parser.parse_args()
    card_digest = digest(Path(__file__).with_name("scorecard.toml"))
    if args.command == "plan":
        workload = None
        if args.stage == "B":
            if args.workload is None:
                parser.error("Stage B requires --workload")
            raw_workload = args.workload.read_bytes()
            estimate = json.loads(raw_workload.decode("utf-8-sig"))
            workload = {
                "overlap": workload_overlap(estimate),
                "source": estimate["source"].strip(),
                "sha256": hashlib.sha256(raw_workload).hexdigest(),
            }
        elif args.workload is not None:
            parser.error("--workload is only used for Stage B")
        tasks = json.loads(args.tasks.read_text(encoding="utf-8-sig"))
        runs = schedule(tasks, args.stage, args.split)
        output: Any = {
            "stage": args.stage,
            "split": args.split,
            "tasks_digest": digest(args.tasks),
            "scorecard": card_digest,
            "workload": workload,
            "runs": runs,
        }
    elif args.command == "usage":
        summaries = json.loads(args.summary.read_text(encoding="utf-8-sig"))
        output = {transcript: usage(summary) for transcript, summary in summaries.items()}
    else:
        plan = json.loads(args.plan.read_text(encoding="utf-8-sig"))
        if plan["scorecard"] != card_digest:
            raise ValueError("scorecard changed since scheduling")
        if args.command == "arm":
            if digest(args.tasks) != plan["tasks_digest"]:
                raise ValueError("task inventory changed since scheduling")
            by_attempt = {r["id"]: r for r in plan["runs"]}
            run = by_attempt[args.attempt]
            tasks = json.loads(args.tasks.read_text(encoding="utf-8-sig"))
            task = next(t for t in tasks if t["id"] == run["task"])
            print(prepare_arm(run, task, args.checkout, args.artifact))
            return
        measurements = json.loads(args.measurements.read_text(encoding="utf-8-sig"))
        if args.command == "review":
            by_id = collect(plan, measurements)
            output = [
                {"id": key, "evidence": by_id[key]["review_evidence"]} for key in sorted(by_id)
            ]
        else:
            reviews = json.loads(args.reviews.read_text(encoding="utf-8-sig"))
            output = evaluate(plan, measurements, reviews)
    print(json.dumps(output, indent=2, allow_nan=False))


if __name__ == "__main__":
    main()
