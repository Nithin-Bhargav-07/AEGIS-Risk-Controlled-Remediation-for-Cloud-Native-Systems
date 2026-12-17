"""Digital-twin recovery certification (AEGIS contribution C3)."""
from aegis.twin.provisioner import SimulatedTwin, TwinRun
from aegis.twin.slo import SLODefinition, SLISnapshot, SLOResult, compute_sli, evaluate_slo
from aegis.twin.verify import (
    NonInferiorityResult,
    RecoveryCertificate,
    certify_recovery,
    non_inferiority_test,
)

__all__ = [
    "NonInferiorityResult",
    "RecoveryCertificate",
    "SLODefinition",
    "SLISnapshot",
    "SLOResult",
    "SimulatedTwin",
    "TwinRun",
    "certify_recovery",
    "compute_sli",
    "evaluate_slo",
    "non_inferiority_test",
]
