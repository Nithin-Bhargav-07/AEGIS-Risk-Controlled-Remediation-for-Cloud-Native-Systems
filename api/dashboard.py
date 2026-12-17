"""
AEGIS Streamlit Dashboard.

Provides real-time visibility into:
  - Active incidents by cluster and severity
  - AI Judge evaluation scores
  - Incident trend charts
  - RAG retrieval quality metrics
  - Long-term memory summaries
"""
from __future__ import annotations

import json
import os
from datetime import datetime, timezone, timedelta

import pandas as pd
import requests
import streamlit as st

API_BASE = os.getenv("API_BASE_URL", "http://localhost:8000")

st.set_page_config(
    page_title="AEGIS",
    page_icon="🤖",
    layout="wide",
    initial_sidebar_state="expanded",
)

# ── CSS ────────────────────────────────────────────────────────────────────
st.markdown("""
<style>
.severity-sev0 { background:#FF0000; color:white; padding:4px 10px; border-radius:4px; font-weight:bold; }
.severity-sev1 { background:#FF6600; color:white; padding:4px 10px; border-radius:4px; font-weight:bold; }
.severity-sev2 { background:#FFAA00; color:black; padding:4px 10px; border-radius:4px; font-weight:bold; }
.severity-sev3 { background:#0099FF; color:white; padding:4px 10px; border-radius:4px; font-weight:bold; }
.severity-sev4 { background:#00CC00; color:white; padding:4px 10px; border-radius:4px; font-weight:bold; }
</style>
""", unsafe_allow_html=True)

# ── Sidebar ────────────────────────────────────────────────────────────────
with st.sidebar:
    st.title("🤖 AEGIS")
    st.caption("Autonomous K8s Incident Response")
    st.divider()

    page = st.radio("Navigation", [
        "📊 Overview",
        "🚨 Incidents",
        "🤖 AI Judge",
        "🔍 RAG Explorer",
        "🏗 Clusters",
    ])

    st.divider()

    if st.button("🔄 Trigger Test Incident", use_container_width=True):
        try:
            resp = requests.post(f"{API_BASE}/api/v1/incidents/trigger",
                                 json={"cluster": "customer-api-prod"}, timeout=10)
            if resp.ok:
                data = resp.json()
                st.success(f"Triggered: {data['incident_id']}")
            else:
                st.error(f"Failed: {resp.status_code}")
        except Exception as e:
            st.error(f"API unavailable: {e}")

    if st.button("📚 Embed Runbooks", use_container_width=True):
        try:
            resp = requests.post(f"{API_BASE}/api/v1/rag/embed", json={}, timeout=60)
            if resp.ok:
                data = resp.json()
                st.success(f"Indexed {data['chunks_indexed']} chunks")
            else:
                st.error(f"Failed: {resp.status_code}")
        except Exception as e:
            st.error(f"Error: {e}")


def fetch(endpoint: str, params: dict = None):
    try:
        resp = requests.get(f"{API_BASE}{endpoint}", params=params, timeout=10)
        if resp.ok:
            return resp.json()
    except Exception:
        pass
    return None


# ── Pages ──────────────────────────────────────────────────────────────────
if page == "📊 Overview":
    st.title("📊 AEGIS — Platform Overview")

    metrics = fetch("/api/v1/metrics")
    eval_summary = fetch("/api/v1/evaluation/summary")

    if metrics:
        col1, col2, col3, col4 = st.columns(4)
        totals = metrics.get("totals", {})
        col1.metric("Total Incidents", totals.get("total", 0))
        col2.metric("Open", totals.get("open_count", 0), delta_color="inverse")
        col3.metric("Active", totals.get("active_count", 0))
        col4.metric("Resolved", totals.get("resolved_count", 0))

        st.divider()
        col1, col2 = st.columns(2)

        with col1:
            st.subheader("Incidents by Severity")
            sev_data = metrics.get("by_severity", {})
            if sev_data:
                df_sev = pd.DataFrame(list(sev_data.items()), columns=["Severity", "Count"])
                st.bar_chart(df_sev.set_index("Severity"))

        with col2:
            st.subheader("Incidents by Cluster")
            cluster_data = metrics.get("by_cluster", {})
            if cluster_data:
                df_cl = pd.DataFrame(list(cluster_data.items()), columns=["Cluster", "Count"])
                st.bar_chart(df_cl.set_index("Cluster"))

    if eval_summary:
        st.divider()
        st.subheader("🤖 AI Judge Summary")
        col1, col2, col3, col4 = st.columns(4)
        col1.metric("Avg Score", f"{eval_summary.get('avg_overall_score', 0):.0%}")
        col2.metric("Pass Rate",
                    f"{eval_summary.get('pass_count', 0) / max(1, eval_summary.get('total_evaluations', 1)):.0%}")
        col3.metric("Pass", eval_summary.get("pass_count", 0))
        col4.metric("Fail", eval_summary.get("fail_count", 0))

elif page == "🚨 Incidents":
    st.title("🚨 Incident Feed")

    col1, col2, col3 = st.columns(3)
    severity_filter = col1.selectbox("Severity", ["All", "SEV-0", "SEV-1", "SEV-2", "SEV-3", "SEV-4"])
    status_filter = col2.selectbox("Status", ["All", "open", "active", "resolved"])
    cluster_filter = col3.selectbox("Cluster",
        ["All", "payment-prod", "customer-api-prod", "analytics-prod",
         "monitoring-cluster", "ml-serving-prod"])

    params = {"limit": 100}
    if severity_filter != "All":
        params["severity"] = severity_filter
    if status_filter != "All":
        params["status"] = status_filter
    if cluster_filter != "All":
        params["cluster"] = cluster_filter

    data = fetch("/api/v1/incidents", params=params)
    if data and data.get("items"):
        df = pd.DataFrame(data["items"])
        st.caption(f"Showing {len(df)} of {data.get('total', 0)} incidents")
        st.dataframe(
            df[["incident_id", "cluster_name", "incident_type", "severity",
                "status", "root_cause", "created_at"]],
            use_container_width=True,
        )
    else:
        st.info("No incidents found matching filters.")

elif page == "🤖 AI Judge":
    st.title("🤖 AI-as-a-Judge Evaluation")

    summary = fetch("/api/v1/evaluation/summary")
    if summary and summary.get("total_evaluations", 0) > 0:
        cols = st.columns(4)
        cols[0].metric("Evaluations", summary.get("total_evaluations", 0))
        cols[1].metric("Overall Score", f"{summary.get('avg_overall_score', 0):.2f}")
        cols[2].metric("Remediation Quality", f"{summary.get('avg_remediation_quality', 0):.2f}")
        cols[3].metric("Hallucination Risk", f"{summary.get('avg_hallucination_risk', 0):.2f}")

        st.divider()
        dimension_data = {
            "Severity Correctness": summary.get("avg_severity_score", 0),
            "Retrieval Relevance": summary.get("avg_retrieval_relevance", 0),
            "Remediation Quality": summary.get("avg_remediation_quality", 0),
            "Operational Safety": summary.get("avg_operational_safety", 0),
        }
        df_dims = pd.DataFrame(list(dimension_data.items()), columns=["Dimension", "Score"])
        st.bar_chart(df_dims.set_index("Dimension"))

    records = fetch("/api/v1/evaluation/records", {"limit": 20})
    if records:
        st.subheader("Recent Evaluations")
        df = pd.DataFrame(records)
        if not df.empty:
            st.dataframe(
                df[["incident_id", "overall_score", "pass_fail",
                    "severity_score", "retrieval_relevance",
                    "remediation_quality", "hallucination_risk", "created_at"]],
                use_container_width=True,
            )

elif page == "🔍 RAG Explorer":
    st.title("🔍 RAG Retrieval Explorer")
    query = st.text_input("Enter retrieval query", placeholder="Kubernetes CrashLoopBackOff fix steps")

    col1, col2, col3 = st.columns(3)
    incident_type_filter = col1.selectbox("Filter by incident type",
        ["All", "CrashLoopBackOff", "OOMKilled", "APILatencySpike", "DBTimeout",
         "DiskPressure", "RBACUnauthorized"])
    top_k = col2.slider("Max results", min_value=1, max_value=20, value=5)
    threshold = col3.slider("Similarity threshold", min_value=0.0, max_value=1.0,
                            value=0.50, step=0.05,
                            help="Lower = more results but less relevant. Start at 0.50.")

    if st.button("🔍 Search") and query:
        params = {"query": query, "top_k": top_k, "similarity_threshold": threshold}
        if incident_type_filter != "All":
            params["incident_type"] = incident_type_filter

        results = fetch("/api/v1/rag/search", params=params)
        if results and results.get("results"):
            st.caption(f"{len(results['results'])} chunks found (threshold: {threshold:.2f})")
            for i, chunk in enumerate(results["results"]):
                with st.expander(
                    f"[{i+1}] {chunk.get('runbook_title', '?')} "
                    f"(score: {chunk.get('similarity_score', 0):.3f})"
                ):
                    st.markdown(f"**Incident Type**: `{chunk.get('incident_type', '?')}`")
                    st.markdown(f"**Chunk index**: {chunk.get('chunk_index', 0)}")
                    st.text(chunk.get("content", ""))
        else:
            st.warning("No results found. Either runbooks are not embedded yet, or try lowering the similarity threshold.")

elif page == "🏗 Clusters":
    st.title("🏗 Cluster Registry")

    clusters = fetch("/api/v1/clusters")
    if clusters:
        for cluster in clusters:
            criticality = cluster.get("business_criticality", "UNKNOWN")
            color = {"CRITICAL": "🔴", "HIGH": "🟠", "MEDIUM": "🟡", "LOW": "🟢"}.get(criticality, "⚪")

            with st.expander(f"{color} **{cluster['cluster_name']}** — {criticality} | {cluster.get('region', '?')}"):
                col1, col2, col3, col4 = st.columns(4)
                col1.metric("Total Incidents", cluster.get("total_incidents", 0))
                col2.metric("Open", cluster.get("open_incidents", 0))
                col3.metric("SEV-0", cluster.get("sev0_count", 0))
                col4.metric("SEV-1", cluster.get("sev1_count", 0))
                avg = cluster.get("avg_eval_score")
                if avg:
                    st.progress(float(avg), text=f"Avg AI Judge Score: {float(avg):.0%}")
    else:
        st.info("No cluster data available.")
