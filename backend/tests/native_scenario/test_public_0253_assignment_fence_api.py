"""Original real-overlap/isolation/rollback oracles on exact public0253."""
from public_qualification_support import (
    service, scenario_service, qual_api_service, actors, isolated_rate_limits, qualification_index,
)
from test_work_order_assignment_fence_api import (
    test_actual_overlap_preserves_per_asset_version_role_distinctness,
    test_assignment_audit_failure_rolls_back_and_transaction_lock_does_not_survive,
    test_unsupported_assignment_isolation_fails_closed_without_mutation,
)
