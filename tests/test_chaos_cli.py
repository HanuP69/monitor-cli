"""Recovery command contract and worker crash handling without stopping containers."""

import json
from unittest.mock import Mock, call

import pytest
from typer.testing import CliRunner

from nexus import chaos, relay, worker
from nexus.cli.app import app

runner = CliRunner()


@pytest.mark.parametrize("scenario", chaos.SCENARIOS)
def test_scenario_dispatches_only_requested_failure(monkeypatch, scenario):
    run = Mock(return_value={"scenario": scenario, "passed": True})
    monkeypatch.setattr(chaos, "run", run)
    result = runner.invoke(app, ["chaos", "test", "--scenario", scenario, "--json"])
    assert result.exit_code == 0
    assert json.loads(result.stdout) == run.return_value
    run.assert_called_once_with(scenario)


@pytest.mark.parametrize("args", [
    [], ["--suite", "unknown"], ["--scenario", "unknown"],
    ["--scenario", "worker-crash-after-read", "--suite", "reliability"],
])
def test_invalid_selection_never_injects_a_failure(monkeypatch, args):
    run = Mock()
    monkeypatch.setattr(chaos, "run", run)
    result = runner.invoke(app, ["chaos", "test", *args])
    assert result.exit_code != 0
    run.assert_not_called()


def test_suite_reports_every_result_and_fails_on_partial_success(monkeypatch):
    def run(key):
        return {"scenario": key, "passed": key != "stale-worker-overwrite"}

    monkeypatch.setattr(chaos, "run", run)
    result = runner.invoke(app, ["chaos", "test", "--suite", "reliability", "--json"])
    assert result.exit_code == 1
    assert json.loads(result.stdout) == [run(s) for s in chaos.SCENARIOS]


def test_text_output_includes_failed_observation(monkeypatch):
    check = {"name": "diagnoses", "observed": 2, "expected": 1, "passed": False}
    monkeypatch.setattr(chaos, "run", lambda key: {"scenario": key, "checks": [check], "passed": False})
    result = runner.invoke(app, ["chaos", "test", "--scenario", "duplicate-event-delivery"])
    assert result.exit_code == 1
    assert "diagnoses" in result.stdout and "observed=2" in result.stdout and "expected=1" in result.stdout


@pytest.fixture
def compose(monkeypatch):
    command = Mock()
    monkeypatch.setattr(chaos, "_compose", command)
    monkeypatch.setattr(chaos, "_new_incident", Mock(return_value="INC-1"))
    monkeypatch.setattr(relay, "OutboxRelay", Mock())
    return command


@pytest.mark.parametrize("mode,before", [("after_read", 0), ("after_persist", 1)])
def test_worker_crash_checks_durability_on_each_side_of_recovery(monkeypatch, compose, mode, before):
    monkeypatch.setattr(chaos, "_stream_idle", lambda: True)
    monkeypatch.setattr(chaos, "_run_victim", Mock(return_value=9))
    monkeypatch.setattr(chaos, "_pending", Mock(side_effect=[1, 0]))
    monkeypatch.setattr(chaos, "_counts", Mock(side_effect=[{"diagnoses": before}, {"diagnoses": 1}]))
    monkeypatch.setattr(chaos, "_rescue", Mock(return_value=True))
    report = chaos.run("worker-crash-" + mode.replace("_", "-"))
    assert report["passed"], report
    chaos._run_victim.assert_called_once_with(mode)
    chaos._rescue.assert_called_once_with("INC-1")
    assert compose.call_args_list == [call("stop", "worker"), call("up", "-d", "worker")]


@pytest.mark.parametrize("pending,lag", [(1, 0), (0, 1), (0, None)])
def test_existing_or_unknown_backlog_prevents_rehearsal(monkeypatch, compose, pending, lag):
    client = Mock()
    client.xinfo_groups.return_value = [
        {"name": chaos.get_settings().consumer_group, "pending": pending, "lag": lag}
    ]
    monkeypatch.setattr(chaos.bus, "get_client", lambda: client)
    monkeypatch.setattr(chaos.bus, "ensure_group", Mock())
    assert not chaos.run("worker-crash-after-read")["passed"]
    chaos._new_incident.assert_not_called()
    client.xack.assert_not_called()
    compose.assert_called_with("up", "-d", "worker")


def test_worker_restored_if_setup_fails(monkeypatch, compose):
    monkeypatch.setattr(chaos, "_stream_idle", Mock(side_effect=RuntimeError("probe failed")))
    with pytest.raises(RuntimeError, match="probe failed"):
        chaos.run("worker-crash-after-persist")
    compose.assert_called_with("up", "-d", "worker")


def test_rescuer_leaves_unsuccessful_and_unrelated_jobs_unacknowledged(monkeypatch):
    w = Mock()
    w.reclaim_stale.return_value = [("1-0", {"incident_id": "other"}), ("2-0", {"incident_id": "target"})]
    w.process.return_value = False
    monkeypatch.setattr(worker, "InvestigationWorker", Mock(return_value=w))
    monkeypatch.setattr(chaos.bus, "acknowledge", Mock())
    assert not chaos._rescue("target")
    w.process.assert_called_once_with("2-0", {"incident_id": "target"})
    chaos.bus.acknowledge.assert_not_called()


def test_redis_outage_restores_both_services_if_publish_raises(compose):
    relay.OutboxRelay.return_value.publish_batch.side_effect = RuntimeError("publish failed")
    with pytest.raises(RuntimeError, match="publish failed"):
        chaos.run("redis-outage-during-investigation")
    assert compose.call_args_list == [
        call("stop", "relay"), call("stop", "redis"),
        call("up", "-d", "redis"), call("up", "-d", "relay"),
    ]
