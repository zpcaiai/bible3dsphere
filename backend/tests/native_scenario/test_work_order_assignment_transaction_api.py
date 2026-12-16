"""Actual psycopg2 connection configuration boundary, not a DB/auth test double."""
from contextlib import closing
import json

from test_choice_boundary import isolated_rate_limits, register, scenario_service, service
from test_qualification_and_blind_eval_api import actors, qual_api_service, _bound_runtime_pool, _configure_env
from test_work_order_assignment_fence_api import make_orders, snapshot, assign


def test_autocommit_host_configuration_cannot_release_assignment_locks_between_statements(
    qual_api_service, actors, isolated_rate_limits, monkeypatch,
):
    _configure_env(monkeypatch, actors)
    person = actors["content_reviewer"][0]
    monkeypatch.setenv("AI_FORMATION_THEOLOGY_REVIEWERS", person)
    database = qual_api_service["operator_db"]
    slots = make_orders(database, actors, "same-asset")
    before = snapshot(database, slots)
    runtime_factory = qual_api_service["runtime_db"]

    def autocommit_factory():
        connection = runtime_factory()
        connection.autocommit = True
        assert connection.get_backend_pid() > 0 and connection.autocommit is True
        print("ASSIGNMENT_CONNECTION_MODE " + json.dumps({"backend_pid": connection.get_backend_pid(),
              "autocommit": connection.autocommit}), flush=True)
        return connection

    misconfigured_host = {**qual_api_service, "runtime_db": autocommit_factory}
    with _bound_runtime_pool(misconfigured_host):
        rejected = assign(qual_api_service["client"], slots[0], actors["theology_reviewer"][1], person)
    after = snapshot(database, slots)
    assert rejected.status_code == 409, rejected.text
    assert rejected.json()["detail"] == "Reviewer assignment requires an explicit database transaction"
    assert after == before
    with _bound_runtime_pool(qual_api_service):
        recovered = assign(qual_api_service["client"], slots[0], actors["theology_reviewer"][1], person)
    final = snapshot(database, slots)
    assert recovered.status_code == 200, recovered.text
    assert sum(row[5] == "ASSIGNED" for row in final[0]) == len(final[1]) == 1
