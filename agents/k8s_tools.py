"""
Kubernetes investigation tools (simulated).

These ``@tool`` functions are bound to the DecisionAgent's LLM through
``bind_tools()``. They read from the active
:class:`~agents.observations.ObservationStore` and format the result the way
``kubectl`` and the metrics API would.

Deliberate design constraints:

* **No incident label.** The tools take a target (pod, namespace, node, time
  window) and nothing else. There is no ``incident_type`` argument, so the
  ground truth cannot leak into the evidence through the tool boundary.
* **Deterministic.** Identical observations produce identical output. No
  randomness, so a run can be replayed and audited.
* **Honest about absence.** When the store has no matching observations the
  tool says so instead of inventing plausible data. That absence is information
  the evidence-quality gate can act on.

In a production deployment these functions would be replaced by the Kubernetes
Python client, the metrics-server or Prometheus HTTP API, and the Events API.
The signatures are already the ones a real implementation would use.
"""
from __future__ import annotations

from langchain_core.tools import tool

from agents.observations import ObservationStore, get_active_store

# Reference capacities used to turn raw usage into a percentage. A real
# deployment would read these from the Node object's status.capacity.
_NODE_CPU_CORES = 16.0
_NODE_MEMORY_MIB = 16384.0


def _store() -> ObservationStore | None:
    return get_active_store()


def _no_store() -> str:
    return (
        "Error: no telemetry source is attached to this incident.\n"
        "The investigation tools need a cluster connection. Nothing was queried."
    )


def _health_state(store: ObservationStore, pod: str, namespace: str) -> dict[str, object]:
    """Infer pod state from observed events and metric samples only."""
    events = store.events(pod=pod, namespace=namespace)
    metrics = store.latest_pod_metrics(pod=pod, namespace=namespace)

    reasons = {event.reason for event in events}
    restart_count = metrics.get("restart_count")
    if not isinstance(restart_count, int):
        restart_count = sum(
            int(event.payload.get("event", {}).get("count") or 1)
            for event in events
            if event.reason == "BackOff"
        )

    exit_code = metrics.get("exit_code")
    state, reason = "Running", ""
    last_reason: str | None = None
    last_exit: int | None = None

    oom = any(reason_name in {"OOMKilling", "OOMKilled", "SystemOOM"} for reason_name in reasons) or exit_code == 137
    evicted = "Evicted" in reasons
    backing_off = "BackOff" in reasons or "Failed" in reasons

    if oom:
        last_reason, last_exit = "OOMKilled", 137
        state, reason = "Waiting", "CrashLoopBackOff"
    elif evicted:
        last_reason, last_exit = "Evicted", 1
        state, reason = "Pending", "Evicted"
    elif backing_off:
        last_reason, last_exit = "Error", int(exit_code) if isinstance(exit_code, int) else 1
        state, reason = "Waiting", "CrashLoopBackOff"

    ready = "True" if state == "Running" else "False"
    return {
        "state": state,
        "reason": reason,
        "last_reason": last_reason,
        "last_exit": last_exit,
        "ready": ready,
        "restart_count": restart_count,
        "metrics": metrics,
    }


def _format_events(store: ObservationStore, events) -> str:
    if not events:
        return "  <none>"
    rows = [
        f"  {event.event_type:<8} {event.reason:<16} "
        f"{store.format_age(event.observed_at):<5} kubelet  {event.message}"
        for event in events
    ]
    return "\n".join(rows)


@tool
def kubectl_describe_pod(pod_name: str, namespace: str = "default") -> str:
    """
    Describe a Kubernetes pod.

    Returns the pod's current state, restart count, last termination reason and
    exit code, resource usage, and recent events. Use this first to establish
    whether the workload is actually unhealthy and why.
    """
    store = _store()
    if store is None:
        return _no_store()

    pod, note = store.resolve_pod(pod_name, namespace)
    if pod is None:
        return (
            f'Error from server (NotFound): pods "{pod_name}" not found in '
            f'namespace "{namespace}". Observed pods in this namespace: '
            f'{", ".join(store.pods(namespace)) or "none"}.'
        )

    health = _health_state(store, pod, namespace)
    metrics = health["metrics"]
    events = store.events(pod=pod, namespace=namespace)
    node = next((item.node for item in store.observations if item.pod == pod and item.node), None)

    state_block = f"    State:          {health['state']}"
    if health["reason"]:
        state_block += f"\n      Reason:       {health['reason']}"
    if health["last_reason"]:
        state_block += (
            f"\n    Last State:     Terminated"
            f"\n      Reason:       {health['last_reason']}"
            f"\n      Exit Code:    {health['last_exit']}"
        )

    usage_lines = "      <not reported by metrics-server>"
    if metrics:
        cpu = metrics.get("cpu_millicores")
        mem = metrics.get("memory_mib")
        parts = []
        if isinstance(cpu, (int, float)):
            parts.append(f"cpu:          {int(cpu)}m")
        if isinstance(mem, (int, float)):
            parts.append(f"memory:       {int(mem)}Mi")
        if parts:
            usage_lines = "\n".join(f"      {part}" for part in parts)

    resolved = f"\nResolved:     {note}" if note else ""
    conditions = (
        f"  Initialized       True\n"
        f"  Ready             {health['ready']}\n"
        f"  ContainersReady   {health['ready']}\n"
        f"  PodScheduled      True"
    )

    return f"""Name:         {pod}
Namespace:    {namespace}
Node:         {node or '<unknown>'}
Labels:       app={pod.split('-')[0]}
Status:       {'Running' if health['state'] == 'Running' else health['state']}{resolved}

Containers:
  {pod.split('-')[0]}:
{state_block}
    Ready:            {health['ready']}
    Restart Count:    {health['restart_count']}
    Resource Usage:
{usage_lines}

Conditions:
  Type              Status
  ----              ------
{conditions}

Events:
  Type     Reason            Age   From     Message
  ----     ------            ---   ----     -------
{_format_events(store, events)}
"""


@tool
def get_pod_logs(pod_name: str, namespace: str = "default", tail: int = 50,
                 minutes: int = 15) -> str:
    """
    Fetch recent container logs for a pod.

    Returns the raw log lines as the application emitted them. Use this to find
    error messages, stack traces, and failure patterns. Use ``tail=100`` for
    intermittent issues and a larger ``minutes`` window if the pod restarted.
    """
    store = _store()
    if store is None:
        return _no_store()

    pod, note = store.resolve_pod(pod_name, namespace)
    if pod is None:
        return (
            f'Error from server (NotFound): pods "{pod_name}" not found in '
            f'namespace "{namespace}".'
        )

    rows = store.application_logs(pod=pod, namespace=namespace, tail=tail, minutes=minutes)
    if not rows:
        return (
            f"No application log lines for pod {pod} in namespace {namespace} "
            f"in the last {minutes} minutes."
        )

    lines = [
        f"{row.observed_at.strftime('%Y-%m-%dT%H:%M:%SZ')} {row.level:<5} {row.message}"
        for row in rows
    ]
    header = f"# pod={pod} namespace={namespace} lines={len(lines)}"
    if note:
        header += f"\n# {note}"
    return header + "\n" + "\n".join(lines)


@tool
def get_node_metrics(cluster: str = "", window_minutes: int = 5) -> str:
    """
    Get CPU and memory usage for the nodes hosting this workload.

    Use this when investigating resource pressure: OOM kills, CPU throttling,
    evictions, or scheduling failures. Percentages are derived from the pod
    samples reported in the current observation window.
    """
    store = _store()
    if store is None:
        return _no_store()

    usage = store.node_usage()
    if not usage:
        return (
            f"metrics-server returned no samples for cluster {store.cluster or cluster} "
            f"in the last {window_minutes} minutes."
        )

    lines = [
        f"{'NODE':<38} {'CPU(cores)':<12} {'CPU%':<7} {'MEMORY':<12} {'MEMORY%':<9} {'CONDITIONS'}",
        "-" * 108,
    ]
    for node in sorted(usage):
        cpu = usage[node]["cpu_millicores"]
        mem = usage[node]["memory_mib"]
        cpu_pct = min(100.0, cpu / (_NODE_CPU_CORES * 1000.0) * 100.0)
        mem_pct = min(100.0, mem / _NODE_MEMORY_MIB * 100.0)
        conditions = []
        if mem_pct >= 85:
            conditions.append("MemoryPressure=True")
        if cpu_pct >= 90:
            conditions.append("CPUThrottling=True")
        lines.append(
            f"{node:<38} {int(cpu)}m{'':<8} {cpu_pct:<7.0f} "
            f"{int(mem)}Mi{'':<7} {mem_pct:<9.0f} "
            f"{','.join(conditions) or 'Ready'}"
        )

    lines.append("")
    lines.append(
        f"Cluster: {store.cluster or cluster or 'unknown'}  |  "
        f"Nodes observed: {len(usage)}  |  Source: pod metric samples"
    )
    return "\n".join(lines)


@tool
def get_recent_events(namespace: str = "default", minutes: int = 10) -> str:
    """
    Get recent Kubernetes warning events in a namespace.

    Use this for cluster-level signals: scheduling failures, image pull errors,
    probe failures, evictions, and resource quota violations.
    """
    store = _store()
    if store is None:
        return _no_store()

    events = store.events(namespace=namespace, minutes=minutes)
    header = f"{'TYPE':<8} {'REASON':<16} {'AGE':<6} {'FROM':<12} {'MESSAGE'}"
    separator = "-" * 100

    if not events:
        return (
            f"Namespace: {namespace}\n\nNo warning events in the last {minutes} minutes."
        )

    rows = "\n".join(
        f"{event.event_type:<8} {event.reason:<16} "
        f"{store.format_age(event.observed_at):<6} kubelet      {event.message}"
        for event in events
    )
    return (
        f"Namespace: {namespace}\n\n{header}\n{separator}\n{rows}\n\n"
        f"({len(events)} warning events in the last {minutes} minutes)"
    )
