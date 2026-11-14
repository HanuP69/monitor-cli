from nexus.patterns.strategy import (
    BayesianDiagnosisStrategy,
    RuleBasedDiagnosisStrategy,
    DiagnosisContext,
)
from nexus.patterns.observer import IncidentSubject, SlackNotificationObserver, AuditLogObserver
from nexus.patterns.state import IncidentStateMachine, TriggeredState, ResolvedState
from nexus.patterns.command import RestartPodCommand, RemediationInvoker
from nexus.patterns.factory import TelemetryAdapterFactory, NotificationFactory
from nexus.patterns.decorator import BaseDiagnosisService, CachingDecorator, LoggingMetricsDecorator
from nexus.patterns.chain_of_responsibility import build_default_chain
from nexus.patterns.singleton import DatabaseConnectionPoolSingleton
from nexus.patterns.builder import IncidentReportBuilder
from nexus.patterns.adapter import OpenTelemetryAdapter, JaegerTraceAdapter


def test_strategy_switching():
    ctx = DiagnosisContext(BayesianDiagnosisStrategy())
    assert ctx.strategy.name == "bayesian"
    ctx.set_strategy(RuleBasedDiagnosisStrategy())
    assert ctx.strategy.name == "rule_based"
    result = ctx.diagnose(service="svc", symptoms=[], logs=[])
    assert "rootCause" in result or "root_cause" in result


def test_observer_notifications():
    subject = IncidentSubject({"id": "INC-1"})
    slack = SlackNotificationObserver()
    audit = AuditLogObserver()
    subject.attach(slack)
    subject.attach(audit)
    subject.notify({"type": "incident_created"})
    assert len(slack.notifications) == 1
    assert len(audit.notifications) == 1


def test_state_transitions():
    sm = IncidentStateMachine()
    assert sm.state == "TRIGGERED"
    sm.handle("investigate")
    assert sm.state == "INVESTIGATING"
    sm.handle("resolve")
    assert sm.state == "RESOLVED"
    # Reopen allowed from resolved.
    sm.handle("reopen")
    assert sm.state == "TRIGGERED"


def test_command_execute_and_undo():
    invoker = RemediationInvoker()
    cmd = RestartPodCommand(service="api")
    result = invoker.execute(cmd)
    assert result["ok"] is True
    assert len(invoker.list_history()) == 1
    undo = invoker.undo_last()
    assert undo["ok"] is True
    assert invoker.list_history() == []


def test_factory_instantiation():
    adapter = TelemetryAdapterFactory.create("prometheus")
    assert adapter.source == "prometheus"
    obs = NotificationFactory.create("slack")
    assert obs.name == "slack"


def test_decorator_chaining():
    base = BaseDiagnosisService(strategy=BayesianDiagnosisStrategy())
    cached = CachingDecorator(base)
    logged = LoggingMetricsDecorator(cached)
    # First call computes, second cached.
    r1 = logged.diagnose(service="svc", symptoms=[], logs=[])
    r2 = logged.diagnose(service="svc", symptoms=[], logs=[])
    assert r1 == r2
    assert cached.hits == 1
    assert logged.calls == 2


def test_chain_of_responsibility():
    chain = build_default_chain()
    payload = {"service": "svc", "metric": "cpu", "value": 90, "baseline": 10, "id": "1"}
    result = chain.handle(payload)
    assert result is not None
    assert result.get("severity") in {"LOW", "HIGH", "CRITICAL"}


def test_singleton_double_checked():
    a = DatabaseConnectionPoolSingleton.get_instance(dsn="db")
    b = DatabaseConnectionPoolSingleton.get_instance(dsn="other")
    assert a is b
    DatabaseConnectionPoolSingleton.reset()


def test_builder_fluent():
    report = (
        IncidentReportBuilder()
        .with_incident("INC-1")
        .with_service("svc")
        .with_root_cause("redis", 0.9)
        .with_evidence({"kind": "metric"})
        .build_dict()
    )
    assert report["incident_id"] == "INC-1"
    assert report["root_cause"] == "redis"
    assert report["evidence"] == [{"kind": "metric"}]


def test_adapters():
    otel = OpenTelemetryAdapter().adapt({"name": "cpu", "value": 1, "attributes": {"x": 1}})
    assert otel["source"] == "opentelemetry"
    jaeger = JaegerTraceAdapter().adapt({"traceID": "t1", "spanID": "s1", "operationName": "op"})
    assert jaeger["trace_id"] == "t1"
