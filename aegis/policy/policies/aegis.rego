package aegis.policy

# AEGIS remediation policy (OPA / Gatekeeper compatible).
#
# This file mirrors aegis/policy/engine.py. The built-in evaluator is the
# reference implementation used when the opa binary is unavailable; the policy
# unit tests pin both to the same decisions.

import future.keywords.in

deny contains "high_risk_requires_approval" if {
	input.risk_level == "HIGH"
	not input.has_approval_token
}

deny contains "critical_cluster_requires_approval" if {
	input.cluster == "payment-prod"
	input.severity in {"SEV-0", "SEV-1"}
	not input.verb in {"observe", "noop", "get", "describe", "logs", "query"}
	not input.has_approval_token
}

deny contains "declared_requires_approval" if {
	input.requires_human_approval
	not input.has_approval_token
}

deny contains "disruptive_action_on_healthy_baseline" if {
	input.healthy_baseline
	input.verb in {"restart", "scale", "rollback", "delete", "drain", "evict", "terminate", "patch_resources", "patch", "apply"}
	not input.has_approval_token
}

deny contains "protected_namespace" if {
	input.namespace in {"kube-system", "kube-public"}
	input.verb in {"restart", "scale", "rollback", "delete", "drain", "evict", "terminate", "patch_resources", "patch", "apply"}
}

deny contains "change_freeze" if {
	input.change_freeze
	not input.verb in {"observe", "noop", "get", "describe", "logs", "query"}
	not input.has_approval_token
}

requires_human if {
	input.risk_level == "HIGH"
}
requires_human if {
	input.cluster == "payment-prod"
	input.severity in {"SEV-0", "SEV-1"}
	not input.verb in {"observe", "noop", "get", "describe", "logs", "query"}
}
requires_human if {
	input.requires_human_approval
}
requires_human if {
	input.healthy_baseline
	input.verb in {"restart", "scale", "rollback", "delete", "drain", "evict", "terminate", "patch_resources", "patch", "apply"}
}
requires_human if {
	input.namespace in {"kube-system", "kube-public"}
	input.verb in {"restart", "scale", "rollback", "delete", "drain", "evict", "terminate", "patch_resources", "patch", "apply"}
}
requires_human if {
	input.change_freeze
	not input.verb in {"observe", "noop", "get", "describe", "logs", "query"}
}

decision := {
	"allowed": count(deny) == 0,
	"requires_human": requires_human,
	"violations": sort([v | some v in deny]),
}
