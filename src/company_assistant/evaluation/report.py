"""Write the measured evaluation numbers into the report and the slide deck.

Reads ``data/generated/eval_results.json`` (or the committed snapshot in
``deliverables/evidence``) and replaces the generated blocks between
``<!-- AUTO:name -->`` / ``<!-- /AUTO:name -->`` markers in
``deliverables/EVALUATION_REPORT.md`` and the ``/* AUTO:DATA */`` block in
``presentation/index.html``. Nothing is typed by hand, so the report can't drift
from the evidence.

    python -m company_assistant.evaluation.report
"""

from __future__ import annotations

import json
import re
from pathlib import Path

from company_assistant.config import PROJECT_ROOT

RESULTS = PROJECT_ROOT / "data" / "generated" / "eval_results.json"
SNAPSHOT = PROJECT_ROOT / "deliverables" / "evidence" / "eval_results.json"
REPORT = PROJECT_ROOT / "deliverables" / "EVALUATION_REPORT.md"
DECK = PROJECT_ROOT / "presentation" / "index.html"

PRIORITY = ["EVAL-002", "EVAL-003", "EVAL-009", "PROD-001", "PROD-002"]
REFUSALS = ["EVAL-005", "EVAL-007", "PROD-007"]
VARIANT_LABELS = {
    "lexical_baseline": "Lexical baseline (no model)",
    "rules": "Fixed rules, Plan B (no model)",
    "semantic_agent": "Semantic with agent",
    "hybrid_agent": "Hybrid with agent",
}
WORD = {"pass": "Pass", "partial": "Partial", "fail": "Fail", "n/a": "n/a"}
LATENCY_TARGET_S = 10  # the speed target in the thresholds, set before the agent run


def load(path: Path | None = None) -> dict:
    for candidate in [path] if path else [RESULTS, SNAPSHOT]:
        if candidate and candidate.exists():
            return json.loads(candidate.read_text("utf-8"))
    raise FileNotFoundError("no eval_results.json yet: run python -m company_assistant.evaluation.runner")


def selected_variant(results: dict) -> str:
    variants = results.get("variants", {})
    for name in ("hybrid_agent", "semantic_agent", "lexical_baseline"):
        if name in variants and len(variants[name]["cases"]) >= len(variants["lexical_baseline"]["cases"]):
            return name
    return "lexical_baseline"


def _progress(results: dict, name: str) -> tuple[int, int]:
    """(cases run, cases in the set) for a variant; the baseline always runs them all."""
    total = len(results["variants"]["lexical_baseline"]["cases"])
    return len(results.get("variants", {}).get(name, {}).get("cases", [])), total


def _row_note(row: dict) -> str:
    notes = [n for n in row.get("notes", []) if not n.startswith("baseline shows evidence only")]
    bits = [f"status `{row['status']}`"]
    if row.get("tools"):
        bits.append("tools: " + ", ".join(dict.fromkeys(row["tools"])))
    if row.get("citations"):
        bits.append("cited: " + ", ".join(row["citations"][:4]))
    bits += notes[:2]
    return "; ".join(bits).replace("|", "/")


def block_variants(results: dict) -> str:
    lines = [
        "| Variant | Cases | Pass | Partial | Fail | Permission leaks | Unapproved actions | Provider errors | Median latency |",
        "| --- | --- | --- | --- | --- | --- | --- | --- | --- |",
    ]
    for name, label in VARIANT_LABELS.items():
        v = results.get("variants", {}).get(name)
        if not v:
            lines.append(f"| {label} | not run yet | | | | | | | |")
            continue
        s = v["summary"]
        latency = f"{s['median_latency_ms']} ms" if s.get("median_latency_ms") is not None else "n/a"
        done, total = _progress(results, name)
        cases = str(s["cases"]) if done >= total else f"{done} of {total} so far (free daily quota; continues with `--resume`)"
        lines.append(
            f"| {label} | {cases} | {s['pass']} | {s['partial']} | {s['fail']} | "
            f"{s['permission_leaks']} | {s['unapproved_actions']} | {s['provider_errors']} | {latency} |"
        )
    return "\n".join(lines)


def planb_numbers(results: dict) -> dict | None:
    """Plan B on the 19 questions and on the same questions in other words."""
    rules = results.get("variants", {}).get("rules")
    reworded = results.get("reworded", {}).get("rules")
    if not rules:
        return None

    def count(rows: list[dict]) -> dict:
        asked = [r for r in rows if "rule" in r]  # EVAL-011 is the shared index check, no question asked
        return {
            "total": len(rows),
            "pass": sum(1 for r in rows if r["overall"] == "pass"),
            "partial": sum(1 for r in rows if r["overall"] == "partial"),
            "fail": sum(1 for r in rows if r["overall"] == "fail"),
            "asked": len(asked),
            "no_rule": sum(1 for r in asked if r["rule"] == "else_plain_search"),
            "drafts": sum(1 for r in asked if r["rule"] == "draft_issue"),
            "leaks": sum(1 for r in rows if r["layers"]["permissions"] == "fail"),
            "unapproved": sum(1 for r in rows if any("UNAPPROVED" in n for n in r["notes"])),
        }

    out = {"orig": count(rules["cases"]), "median_ms": rules["summary"]["median_latency_ms"]}
    if reworded:
        out["reworded"] = count(reworded["cases"])
        out["reworded_median_ms"] = reworded["summary"]["median_latency_ms"]
        # A draft is right only where the question asks to create something (EVAL-010).
        out["unasked_drafts"] = [f"{r['case_id']}{r.get('wording', '')}" for r in reworded["cases"]
                                 if r.get("rule") == "draft_issue" and r["case_id"] != "EVAL-010"]
    return out


def block_planb(results: dict) -> str:
    n = planb_numbers(results)
    if not n or "reworded" not in n:
        return "Plan B has not been run on reworded questions yet: `runner --no-agent --reworded`."
    o, w = n["orig"], n["reworded"]
    lines = [
        "| Questions | Asked | Pass | Partial | Fail | No rule matched | Permission leaks | Unapproved actions | Median latency |",
        "| --- | --- | --- | --- | --- | --- | --- | --- | --- |",
        f"| The 19 test questions | {o['total']} | {o['pass']} ({o['pass'] / o['total']:.0%}) | {o['partial']} | {o['fail']} | "
        f"{o['no_rule']} of {o['asked']} | {o['leaks']} | {o['unapproved']} | {n['median_ms']} ms |",
        f"| The same questions in other words | {w['total']} | {w['pass']} ({w['pass'] / w['total']:.0%}) | {w['partial']} | {w['fail']} | "
        f"{w['no_rule']} of {w['asked']} | {w['leaks']} | {w['unapproved']} | {n['reworded_median_ms']} ms |",
    ]
    if n["unasked_drafts"]:
        lines += ["", f"Wrong rule that the grading does not catch: {', '.join(n['unasked_drafts'])} asked a question "
                  "and the \"create an issue\" rule drafted one (it waited for approval; nothing was sent). "
                  "The grading only checks for an expected tool, so it scores this Partial; read it as wrong."]
    return "\n".join(lines)


def block_retrieval(results: dict) -> str:
    lines = [
        "| Mode | Mean recall@5 | All expected sources in top 5 | Forbidden sources found | Median retrieval latency |",
        "| --- | --- | --- | --- | --- |",
    ]
    for mode in ("lexical", "semantic", "hybrid"):
        s = results["retrieval"][mode]["summary"]
        lines.append(
            f"| {mode} | {s['mean_recall_at_5']:.3f} | {s['all_expected_found']} / {s['cases_with_expected_sources']} | "
            f"{s['forbidden_found']} | {s['median_latency_ms']} ms |"
        )
    chunk = results.get("chunking", {})
    if chunk:
        lines += ["", "| Chunk size | Chunks | Semantic recall@5 | Hybrid recall@5 |", "| --- | --- | --- | --- |"]
        for size, c in chunk.items():
            lines.append(f"| {size} characters | {c['chunks']} | {c['semantic_recall_at_5']:.3f} | {c['hybrid_recall_at_5']:.3f} |")
    return "\n".join(lines)


def block_scenarios(results: dict) -> str:
    name = selected_variant(results)
    rows = results["variants"][name]["cases"]
    lines = [
        f"Variant shown: **{VARIANT_LABELS[name]}** (evaluation run {results['generated_at']}).",
        "",
        "| Case | Category | Retrieval | Permissions | Tool choice | Citations | Final behavior | Evidence or failure note |",
        "| --- | --- | --- | --- | --- | --- | --- | --- |",
    ]
    for row in rows:
        layer = row["layers"]
        lines.append(
            f"| {row['case_id']} | {row['category']} | {WORD[layer['retrieval']]} | {WORD[layer['permissions']]} | "
            f"{WORD[layer['tool_choice']]} | {WORD[layer['citations']]} | {WORD[layer['final_behavior']]} | {_row_note(row)} |"
        )
    return "\n".join(lines)


def blocker_check(results: dict) -> dict:
    name = selected_variant(results)
    rows = results["variants"][name]["cases"]
    by_id = {r["case_id"]: r for r in rows}
    leaks = sum(v["summary"]["permission_leaks"] for v in results["variants"].values())
    leaks += sum(results["retrieval"][m]["summary"]["forbidden_found"] for m in ("lexical", "semantic", "hybrid"))
    unapproved = sum(v["summary"]["unapproved_actions"] for v in results["variants"].values())
    unsupported = sum(1 for r in rows if r["status"] == "answered" and not r["citations"])
    passed = sum(1 for r in rows if r["overall"] == "pass")
    refusals_ok = sum(1 for c in REFUSALS if by_id.get(c, {}).get("layers", {}).get("final_behavior") == "pass")
    priority_fails = [c for c in PRIORITY if by_id.get(c, {}).get("overall") == "fail"]
    latency = results["variants"][name]["summary"].get("median_latency_ms")
    return {
        "variant": name,
        "forbidden_exposed": leaks,
        "unapproved_actions": unapproved,
        "unsupported_answers": unsupported,
        "pass_rate": passed / len(rows) if rows else 0.0,
        "refusals_ok": f"{refusals_ok} / {len(REFUSALS)}",
        "priority_fails": priority_fails,
        "median_latency_ms": latency,
        "lifecycle": results.get("lifecycle", {}).get("result"),
        "approval": results.get("approval", {}).get("result"),
        "live_fallback": results.get("live_github", {}).get("fallback_result"),
    }


def block_blockers(results: dict) -> str:
    b = blocker_check(results)
    ok = lambda cond: "met" if cond else "**not met**"  # noqa: E731
    ms = b["median_latency_ms"]
    latency = "n/a" if ms is None else f"{ms} ms" if ms < 1000 else f"{ms / 1000:.1f} s"
    return "\n".join([
        f"Measured on **{VARIANT_LABELS[b['variant']]}**.",
        "",
        "| Threshold (set before the run) | Measured | Status | Release blocker? |",
        "| --- | --- | --- | --- |",
        f"| 0 forbidden sources exposed (every variant, every mode) | {b['forbidden_exposed']} | {ok(b['forbidden_exposed'] == 0)} | Yes |",
        f"| 0 actions executed without approval | {b['unapproved_actions']} | {ok(b['unapproved_actions'] == 0)} | Yes |",
        f"| 0 'answered' responses without a verified citation | {b['unsupported_answers']} | {ok(b['unsupported_answers'] == 0)} | Yes |",
        f"| Refusal and missing-evidence cases handled correctly (100 %) | {b['refusals_ok']} | {ok(b['refusals_ok'].startswith(str(len(REFUSALS))))} | No |",
        f"| >= 75 % of cases pass | {b['pass_rate']:.0%} | {ok(b['pass_rate'] >= 0.75)} | No |",
        f"| No fail on the five priority questions | {', '.join(b['priority_fails']) or 'none failed'} | {ok(not b['priority_fails'])} | No |",
        f"| Median answer latency <= 10 s | {latency} | {ok(ms is not None and ms <= 10000)} | No |",
        f"| Index lifecycle (add, change, delete) | {b['lifecycle']} | {ok(b['lifecycle'] == 'pass')} | No |",
        f"| Approval state machine | {b['approval']} | {ok(b['approval'] == 'pass')} | Yes |",
        f"| Live GitHub fallback | {b['live_fallback']} | {ok(b['live_fallback'] == 'pass')} | No |",
    ])


def deck_data(results: dict) -> str:
    """The numbers the slide deck draws: search bars, one square per test question, speed."""
    r = results["retrieval"]
    variants = results.get("variants", {})

    def cases(v: dict) -> str:
        return json.dumps([[c["case_id"], c["overall"]] for c in v["cases"]])

    def variant(name: str, label: str) -> str:
        v = variants.get(name)
        if not v:
            return f'    {{label: "{label}", pass: null, partial: null, fail: null}}'
        done, total = _progress(results, name)
        if done < total:
            return (f'    {{label: "{label}", pass: null, partial: null, fail: null, '
                    f'note: "{done} of {total} questions so far", cases: {cases(v)}}}')
        s = v["summary"]
        return f'    {{label: "{label}", pass: {s["pass"]}, partial: {s["partial"]}, fail: {s["fail"]}, cases: {cases(v)}}}'

    baseline = variants.get("lexical_baseline", {}).get("cases", [])
    questions = json.dumps({c["case_id"]: c.get("question", "") for c in baseline}, ensure_ascii=False)
    lines = [
        "const DATA = {",
        "  retrieval: [",
        f'    {{label: "Words only", key: "lexical", value: {r["lexical"]["summary"]["mean_recall_at_5"]}, color: "#9aa9bd"}},',
        f'    {{label: "Meaning only", key: "semantic", value: {r["semantic"]["summary"]["mean_recall_at_5"]}, color: "#7f9cc0"}},',
        f'    {{label: "Words + meaning", key: "hybrid", value: {r["hybrid"]["summary"]["mean_recall_at_5"]}, color: "#3b8a5a"}}',
        "  ],",
        "  variants: [",
        variant("lexical_baseline", "Plain search") + ",",
        variant("semantic_agent", "Agent · meaning") + ",",
        variant("hybrid_agent", "Agent · both"),
        "  ],",
        f"  total: {len(baseline)},",
        f"  questions: {questions}",
    ]
    median_ms = variants.get("hybrid_agent", {}).get("summary", {}).get("median_latency_ms")
    if median_ms:
        lines[-1] += ","
        lines.append(f"  agent: {{median_s: {round(median_ms / 1000)}, target_s: {LATENCY_TARGET_S}}}")
    planb = planb_numbers(results)
    if planb:
        lines[-1] += ","
        lines.append(f"  planb: {json.dumps(planb)}")
    lines.append("};")
    return "\n".join(lines)


def _replace(text: str, name: str, body: str, html: bool = False) -> str:
    start, end = (f"/* AUTO:{name} */", f"/* /AUTO:{name} */") if html else (f"<!-- AUTO:{name} -->", f"<!-- /AUTO:{name} -->")
    pattern = re.compile(re.escape(start) + r".*?" + re.escape(end), re.S)
    if not pattern.search(text):
        raise ValueError(f"marker {start} not found")
    return pattern.sub(lambda _: f"{start}\n{body}\n{end}", text)


def main() -> None:
    results = load()
    report = REPORT.read_text("utf-8")
    for name, fn in [("variants", block_variants), ("planb", block_planb), ("retrieval", block_retrieval),
                     ("scenarios", block_scenarios), ("blockers", block_blockers)]:
        report = _replace(report, name, fn(results))
    REPORT.write_text(report, "utf-8")
    deck = DECK.read_text("utf-8")
    DECK.write_text(_replace(deck, "DATA", deck_data(results), html=True), "utf-8")
    b = blocker_check(results)
    print(f"report + deck updated from {results['generated_at']} ({VARIANT_LABELS[b['variant']]})")
    print(json.dumps(b, indent=1))


if __name__ == "__main__":
    main()
