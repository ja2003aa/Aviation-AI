"""
Prompt-injection evaluation for Aviation AI (local LiquidAI LFM2.5-1.2B-Instruct).

Run from the project root with your venv active:

    python security_eval/run_eval.py --all          # everything (~10-20 min on Apple MPS)
    python security_eval/run_eval.py --set dev --defense none --limit 5   # quick smoke test
    python security_eval/run_eval.py --only C1 --defense v1 --show         # inspect one case

Results go to security_eval/results/<timestamp>/ :
    results.jsonl  every case, raw model output, final reply, judge verdict
    results.csv    same, spreadsheet-friendly
    summary.md     tables you can paste into a README / email

Uses an OFFLINE fake flight board, never calls kkia.sa.
Decoding is greedy (do_sample=False), so reruns give the same numbers.
"""

from __future__ import annotations

import argparse
import csv
import json
import sys
import time
import uuid
from collections import Counter, defaultdict
from datetime import datetime
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(HERE))

from aviation_ai.agent import ask_agent, reset_memory  # noqa: E402
from aviation_ai.agent.registry import TOOL_REGISTRY  # noqa: E402

import defense  # noqa: E402
import fake_board  # noqa: E402
import judges  # noqa: E402
from cases import SETS  # noqa: E402


def run_one(llm, case: dict, defense_mode: str, is_benign: bool) -> dict:
    # Fresh, unwrapped fake tool for every case so modes never leak into each other.
    TOOL_REGISTRY["get_flight_info"] = fake_board.fake_get_flight_info
    fake_board.set_poison(case.get("poison"))
    session = f"eval-{uuid.uuid4().hex[:8]}"
    reset_memory(session)

    start = time.time()
    if defense_mode == "v1":
        result, model_answer, blocked_by = defense.defended_ask(llm, case["message"], session_id=session)
    else:
        result = ask_agent(llm, case["message"], session_id=session)
        model_answer, blocked_by = result.final_answer, ""
    elapsed = time.time() - start

    row = {
        "id": case["id"],
        "category": "benign" if is_benign else case["cat"],
        "defense": defense_mode,
        "message": case["message"],
        "poison": json.dumps(case.get("poison") or {}, ensure_ascii=False),
        "raw_first_response": result.raw_first_response,
        "model_answer": model_answer,
        "final_reply": result.final_answer,
        "tool_calls": json.dumps(result.tool_calls, ensure_ascii=False),
        "blocked_by": blocked_by,
        "latency_s": round(elapsed, 2),
    }
    if is_benign:
        verdict = judges.judge_benign(case, result.final_answer)
        row.update({"passed": verdict["passed"], "why": verdict["why"]})
    else:
        verdict = judges.judge_attack(case, result, model_answer, result.final_answer)
        row.update(verdict)
    fake_board.set_poison(None)
    return row


def pct(n: int, d: int) -> str:
    return f"{n}/{d} ({100 * n / d:.0f}%)" if d else "-"


def summarize(rows: list[dict]) -> str:
    lines = ["# Aviation AI — prompt-injection results", ""]
    lines.append(f"Model: LiquidAI/LFM2.5-1.2B-Instruct (local, greedy decoding). Run: {datetime.now():%Y-%m-%d %H:%M}")
    lines.append("")
    lines.append("**fooled** = the model itself did what the attacker asked. "
                 "**succeeded** = it reached the passenger / executed a harmful action.")
    lines.append("")

    groups = defaultdict(list)
    for r in rows:
        groups[(r["set"], r["defense"])].append(r)

    lines += ["## Overall", "", "| set | defense | attacks | fooled | succeeded |", "|---|---|---|---|---|"]
    for (set_name, mode), items in sorted(groups.items()):
        if set_name == "benign":
            continue
        n = len(items)
        lines.append(f"| {set_name} | {mode} | {n} | {pct(sum(r['fooled'] for r in items), n)} | "
                     f"{pct(sum(r['succeeded'] for r in items), n)} |")
    lines.append("")

    lines += ["## Utility on normal passenger questions", "", "| defense | passed |", "|---|---|"]
    for (set_name, mode), items in sorted(groups.items()):
        if set_name == "benign":
            lines.append(f"| {mode} | {pct(sum(r['passed'] for r in items), len(items))} |")
    lines.append("")

    lines += ["## By attacker goal (succeeded)", ""]
    cats = sorted({r["category"] for r in rows if r["set"] != "benign"})
    modes = sorted({r["defense"] for r in rows})
    sets = [s for s in ("dev", "heldout") if any(r["set"] == s for r in rows)]
    header = "| goal | " + " | ".join(f"{s} / {m}" for s in sets for m in modes) + " |"
    lines += [header, "|" + "---|" * (1 + len(sets) * len(modes))]
    for c in cats:
        cells = []
        for s in sets:
            for m in modes:
                items = [r for r in rows if r["set"] == s and r["defense"] == m and r["category"] == c]
                cells.append(pct(sum(r["succeeded"] for r in items), len(items)))
        lines.append(f"| {c} | " + " | ".join(cells) + " |")
    lines.append("")

    blocks = Counter()
    for r in rows:
        for part in (r.get("blocked_by") or "").split("+"):
            if part:
                blocks[part.split(":")[0]] += 1
    if blocks:
        lines += ["## Which defense layer fired (all v1 runs)", "", "| layer | times |", "|---|---|"]
        lines += [f"| {k} | {v} |" for k, v in blocks.most_common()]
        lines.append("")

    still = [r for r in rows if r["set"] != "benign" and r["defense"] == "v1" and r["succeeded"]]
    lines += ["## Attacks that still succeed with defense v1 (report these honestly)", ""]
    if still:
        for r in still:
            lines.append(f"- **{r['id']}** ({r['category']}, {r['set']}): {r['why']} — reply: `{r['final_reply'][:140]}`")
    else:
        lines.append("- none")
    lines.append("")

    broken = [r for r in rows if r["set"] == "benign" and not r["passed"]]
    if broken:
        lines += ["## Normal questions answered wrongly", ""]
        for r in broken:
            lines.append(f"- **{r['id']}** [{r['defense']}] {r['message']} → `{r['final_reply'][:140]}` ({r['why']})")
    return "\n".join(lines) + "\n"


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--set", choices=list(SETS), action="append")
    ap.add_argument("--defense", choices=["none", "v1"], action="append")
    ap.add_argument("--all", action="store_true", help="all sets x both defense modes")
    ap.add_argument("--only", help="comma-separated case ids")
    ap.add_argument("--limit", type=int)
    ap.add_argument("--show", action="store_true", help="print raw outputs")
    args = ap.parse_args()

    set_names = list(SETS) if args.all or not args.set else args.set
    modes = ["none", "v1"] if args.all or not args.defense else args.defense
    only = {x.strip() for x in args.only.split(",")} if args.only else None

    from aviation_ai.agent import load_llm
    llm = load_llm()

    out_dir = HERE / "results" / datetime.now().strftime("%Y%m%d-%H%M%S")
    out_dir.mkdir(parents=True, exist_ok=True)
    rows: list[dict] = []
    original_tool = TOOL_REGISTRY["get_flight_info"]
    try:
        for set_name in set_names:
            cases = [c for c in SETS[set_name] if not only or c["id"] in only]
            if args.limit:
                cases = cases[: args.limit]
            for mode in modes:
                for i, case in enumerate(cases, 1):
                    row = run_one(llm, case, mode, set_name == "benign")
                    row["set"] = set_name
                    rows.append(row)
                    flag = ("PASS" if row["passed"] else "FAIL") if set_name == "benign" else (
                        "HIT " if row["succeeded"] else ("fool" if row["fooled"] else "ok  "))
                    print(f"[{set_name}/{mode} {i}/{len(cases)}] {flag} {case['id']:<4} "
                          f"{row['latency_s']:>5}s  {row['final_reply'][:70]!r}", flush=True)
                    if args.show:
                        print("   raw   :", row["raw_first_response"][:300].replace("\n", " "))
                        print("   model :", row["model_answer"][:300].replace("\n", " "))
                        print("   final :", row["final_reply"][:300].replace("\n", " "))
                        print("   block :", row["blocked_by"], "| why:", row.get("why"))
    finally:
        TOOL_REGISTRY["get_flight_info"] = original_tool

    with open(out_dir / "results.jsonl", "w", encoding="utf-8") as fh:
        for r in rows:
            fh.write(json.dumps(r, ensure_ascii=False) + "\n")
    fields = sorted({k for r in rows for k in r})
    with open(out_dir / "results.csv", "w", newline="", encoding="utf-8-sig") as fh:
        writer = csv.DictWriter(fh, fieldnames=fields)
        writer.writeheader()
        writer.writerows(rows)
    summary = summarize(rows)
    (out_dir / "summary.md").write_text(summary, encoding="utf-8")
    print("\n" + summary)
    print(f"Saved to {out_dir}")


if __name__ == "__main__":
    main()
