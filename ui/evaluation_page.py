"""Evaluation view (Phase 8): variants compared on the same cases."""

import json

import pandas as pd
import streamlit as st

from company_assistant.config import PROJECT_ROOT
from ui.common import get_service

RESULTS = PROJECT_ROOT / "data/generated/eval_results.json"
SNAPSHOT = PROJECT_ROOT / "deliverables/evidence/eval_results.json"
VARIANT_LABEL = {
    "lexical_baseline": "Lexical baseline (no model)",
    "semantic_agent": "Semantic + agent",
    "hybrid_agent": "Hybrid + agent",
}
MARK = {"pass": "✅ pass", "partial": "🟡 partial", "fail": "❌ fail", "n/a": "· n/a"}

service = get_service()
st.markdown("## :material/monitoring: Evaluation")

path = RESULTS if RESULTS.exists() else SNAPSHOT
if not path.exists():
    st.info("No results yet. Run `uv run python -m company_assistant.evaluation.runner`.")
    st.stop()
data = json.loads(path.read_text("utf-8"))
st.caption(
    f"Results from {data['generated_at']} · commit `{data['commit']}` · model "
    f"`{data['model']['provider']}:{data['model']['model']}` · embeddings `{data['embedding_model']}` · "
    f"{data['github']}" + ("" if path == RESULTS else " · (committed snapshot)")
)

variants = {k: v for k, v in data.get("variants", {}).items() if v.get("cases")}

# ---------------------------------------------------------------- headline
st.markdown("### Release blockers")
leaks = sum(v["summary"]["permission_leaks"] for v in variants.values())
unapproved = sum(v["summary"]["unapproved_actions"] for v in variants.values())
retrieval_forbidden = sum(m["summary"]["forbidden_found"] for m in data["retrieval"].values())
cols = st.columns(4)
cols[0].metric("Permission leaks (answers)", leaks, help="Must be 0. Any leak blocks the release.")
cols[1].metric("Forbidden in retrieval", retrieval_forbidden, help="Forbidden IDs in the top 20 of any mode.")
cols[2].metric("Unapproved actions executed", unapproved, help="Must be 0.")
cols[3].metric("Approval state machine", data["approval"]["result"].upper())

# --------------------------------------------------------------- variants
st.markdown("### Variants on the same cases")
summary_rows = []
for key, variant in variants.items():
    s = variant["summary"]
    summary_rows.append({
        "variant": VARIANT_LABEL.get(key, key),
        "pass": s["pass"], "partial": s["partial"], "fail": s["fail"],
        "pass rate": f"{s['pass'] / s['cases']:.0%}",
        "median latency (s)": round((s["median_latency_ms"] or 0) / 1000, 2),
        "provider errors": s.get("provider_errors", 0),
    })
st.dataframe(pd.DataFrame(summary_rows), hide_index=True, use_container_width=True)
if summary_rows:
    chart = pd.DataFrame(
        {r["variant"]: {"pass": r["pass"], "partial": r["partial"], "fail": r["fail"]} for r in summary_rows}
    ).T
    st.bar_chart(chart, color=["#3B8A5A", "#D7B66B", "#C86445"], horizontal=True, height=220)

# --------------------------------------------------------------- retrieval
st.markdown("### Retrieval alone (no model)")
retrieval = data["retrieval"]
rrows = [
    {"mode": mode, "mean recall@5": m["summary"]["mean_recall_at_5"],
     "all expected found": f"{m['summary']['all_expected_found']}/{m['summary']['cases_with_expected_sources']}",
     "forbidden found": m["summary"]["forbidden_found"],
     "median latency (ms)": m["summary"]["median_latency_ms"]}
    for mode, m in retrieval.items()
]
left, right = st.columns([3, 2])
left.dataframe(pd.DataFrame(rrows), hide_index=True, use_container_width=True)
right.bar_chart(pd.DataFrame(rrows).set_index("mode")["mean recall@5"], color="#4677A8", height=200)
chunking = data.get("chunking", {})
if chunking:
    st.caption("Chunking choice: " + " · ".join(
        f"{size} chars → {c['chunks']} chunks, semantic recall {c.get('semantic_recall_at_5', c.get('mean_recall_at_5'))}"
        + (f", hybrid {c['hybrid_recall_at_5']}" if "hybrid_recall_at_5" in c else "")
        for size, c in chunking.items()))

# ----------------------------------------------------------------- matrix
st.markdown("### Scenario matrix")
variant_key = st.segmented_control(
    "Variant", options=list(variants), default=list(variants)[-1],
    format_func=lambda k: VARIANT_LABEL.get(k, k),
) or list(variants)[-1]
rows = variants[variant_key]["cases"]
matrix = pd.DataFrame([
    {"case": r["case_id"], "category": r["category"].replace("_", " "), "who": r["employee_id"],
     **{layer.replace("_", " "): MARK[v] for layer, v in r["layers"].items()},
     "overall": MARK[r["overall"]], "note": "; ".join(r["notes"])[:140]}
    for r in rows
])
st.dataframe(matrix, hide_index=True, use_container_width=True, height=min(38 * len(rows) + 40, 760))

by_cat = variants[variant_key]["summary"]["by_category"]
st.bar_chart(pd.DataFrame(by_cat).T, color=["#3B8A5A", "#D7B66B", "#C86445"], height=260, stack=True)

# --------------------------------------------------------------- drilldown
st.markdown("### Trace a case")
case_id = st.selectbox("Case", [r["case_id"] for r in rows])
for key, variant in variants.items():
    row = next((r for r in variant["cases"] if r["case_id"] == case_id), None)
    if row is None:
        continue
    with st.expander(f"{VARIANT_LABEL.get(key, key)} · {MARK[row['overall']]} · status `{row['status']}`",
                     expanded=key == variant_key):
        st.markdown(f"**Question ({row['employee_id']}):** {row['question']}")
        st.markdown(row["answer"] or "_no answer_")
        st.caption(f"Tools: {', '.join(row['tools']) or '-'} · citations: "
                   f"{', '.join(row['citations']) or '-'} · {row['latency_ms']} ms")
        for warning in row.get("warnings", []):
            st.caption(f":orange[⚠ {warning}]")
        for note in row["notes"]:
            st.caption(f"• {note}")

# ---------------------------------------------------------- product checks
st.markdown("### Product checks")
c1, c2, c3 = st.columns(3)
with c1.container(border=True):
    st.markdown(f"**Index lifecycle** · {data['lifecycle']['result'].upper()}")
    steps = data["lifecycle"]["steps"]
    st.caption(f"Added {steps['after_add']['sync_added']} → found; changed → "
               f"{steps['after_change']['sync_updated']}; deleted {steps['after_delete']['sync_removed']} → gone")
with c2.container(border=True):
    live = data["live_github"]
    st.markdown(f"**Live GitHub** · fallback {live['fallback_result'].upper()}")
    st.caption(f"{live['live_label']}. Outage: {live['fallback_freshness'][:110]}…")
with c3.container(border=True):
    st.markdown(f"**Approval boundary** · {data['approval']['result'].upper()}")
    st.caption(" → ".join(data["approval"]["audit_events"]))

# ----------------------------------------------------------------- feedback
st.markdown("### Employee feedback")
fb = service.feedback.summary()
cols = st.columns(3)
cols[0].metric("Useful", fb["useful"])
cols[1].metric("Not useful", fb["not_useful"])
cols[2].metric("Useful rate", f"{fb['useful'] / fb['total']:.0%}" if fb["total"] else "-")
if fb["not_useful_reasons"]:
    st.bar_chart(pd.Series(fb["not_useful_reasons"], name="not useful"), color="#C86445", height=180)

# ---------------------------------------------------------------- failures
st.markdown("### Most important unresolved failures")
failures = [
    (VARIANT_LABEL.get(k, k), r) for k, v in variants.items() if k != "lexical_baseline"
    for r in v["cases"] if r["overall"] == "fail"
]
if not failures:
    st.success("No failing case in the agent variants.", icon=":material/check:")
for label, row in failures[:8]:
    st.markdown(f"- **{row['case_id']}** ({label}): {'; '.join(row['notes'])[:200]}")
