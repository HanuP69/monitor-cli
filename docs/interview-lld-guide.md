# NEXUS Low Level Design (LLD) Interview Guide (Concept(&&)Coding Mapped)

This guide maps every core topic from **Shrayansh Jain's Concept(&&)Coding LLD Playlist** (`https://www.youtube.com/playlist?list=PLpxM6m39X_t-Rk9lZVVD4U6JycAAIIEDW`) directly to production implementations in `nexus/patterns/`.

---

## 1. Quick Reference: Design Patterns & SOLID Principles

| Pattern (Concept(&&)Coding) | NEXUS Source File | Core Interfaces / Classes | Key Interview Takeaway |
|---|---|---|---|
| **Strategy Pattern** | [`nexus/patterns/strategy.py`](file:///c:/Users/enup1/OneDrive/Desktop/monitor-cli-main/monitor-cli-main/nexus/patterns/strategy.py) | `IDiagnosisStrategy`<br>• `BayesianDiagnosisStrategy`<br>• `RuleBasedDiagnosisStrategy`<br>• `AgenticDiagnosisStrategy`<br>`DiagnosisContext` | Family of interchangeable algorithms encapsulated behind a common interface; swapped dynamically at runtime without modifying the client. |
| **Observer Pattern** | [`nexus/patterns/observer.py`](file:///c:/Users/enup1/OneDrive/Desktop/monitor-cli-main/monitor-cli-main/nexus/patterns/observer.py) | `ISubject`, `IObserver`<br>• `IncidentSubject`<br>• `SlackNotificationObserver`<br>• `PagerDutyObserver`<br>• `AuditLogObserver` | One-to-many dependency; when subject changes state, all registered observers are notified automatically (Loose Coupling). |
| **State Pattern** | [`nexus/patterns/state.py`](file:///c:/Users/enup1/OneDrive/Desktop/monitor-cli-main/monitor-cli-main/nexus/patterns/state.py) | `IIncidentState`<br>• `TriggeredState`<br>• `InvestigatingState`<br>• `ActionRequiredState`<br>• `ResolvedState`<br>`IncidentStateMachine` | Encapsulates state-specific behavior into separate state classes; eliminates massive `if/else` ladders (Finite State Machine). |
| **Command Pattern** | [`nexus/patterns/command.py`](file:///c:/Users/enup1/OneDrive/Desktop/monitor-cli-main/monitor-cli-main/nexus/patterns/command.py) | `ICommand` (`execute()`, `undo()`)<br>• `RestartPodCommand`<br>• `ScaleReplicasCommand`<br>• `RemediationInvoker` | Encapsulates a request as an object; supports undoable operations, queued execution, and audit logging. |
| **Factory Pattern** | [`nexus/patterns/factory.py`](file:///c:/Users/enup1/OneDrive/Desktop/monitor-cli-main/monitor-cli-main/nexus/patterns/factory.py) | `TelemetryAdapterFactory`, `NotificationFactory` | Encapsulates object creation logic; client depends on factory rather than directly instantiating concrete classes. |
| **Decorator Pattern** | [`nexus/patterns/decorator.py`](file:///c:/Users/enup1/OneDrive/Desktop/monitor-cli-main/monitor-cli-main/nexus/patterns/decorator.py) | `IDiagnosisService`<br>• `BaseDiagnosisService`<br>• `CachingDecorator`<br>• `LoggingMetricsDecorator`<br>• `CircuitBreakerDecorator` | Attaches additional responsibilities dynamically to an object without altering its structure or using class inheritance explosion. |
| **Chain of Responsibility** | [`nexus/patterns/chain_of_responsibility.py`](file:///c:/Users/enup1/OneDrive/Desktop/monitor-cli-main/monitor-cli-main/nexus/patterns/chain_of_responsibility.py) | `TelemetryFilterHandler`<br>• `FormatValidationFilter`<br>• `ThresholdAnomalyFilter`<br>• `DeduplicationFilter` | Decouples sender from receivers by giving multiple handlers a chance to process the request sequentially along a chain. |
| **Singleton Pattern** | [`nexus/patterns/singleton.py`](file:///c:/Users/enup1/OneDrive/Desktop/monitor-cli-main/monitor-cli-main/nexus/patterns/singleton.py) | `DatabasePoolSingleton`, `RedisClientSingleton` | Ensures a class has only one instance with a global point of access, implemented using **Double-Checked Locking**. |
| **Builder Pattern** | [`nexus/patterns/builder.py`](file:///c:/Users/enup1/OneDrive/Desktop/monitor-cli-main/monitor-cli-main/nexus/patterns/builder.py) | `IncidentReportBuilder` | Separates construction of a complex object from its representation; fluent method chaining. |
| **Adapter Pattern** | [`nexus/patterns/adapter.py`](file:///c:/Users/enup1/OneDrive/Desktop/monitor-cli-main/monitor-cli-main/nexus/patterns/adapter.py) | `OpenTelemetryAdapter`, `PrometheusAdapter` | Converts incompatible interface of third-party telemetry systems into an interface expected by the internal engine. |

---

## 2. SOLID Principles in NEXUS

1. **S - Single Responsibility Principle (SRP):**
   - Each class does one thing well:
     - `IncidentRepository` only reads/writes incident records in DB.
     - `BayesianDiagnosisStrategy` only calculates mathematical odds.
     - `SlackNotificationObserver` only delivers Slack Webhooks.
2. **O - Open/Closed Principle (OCP):**
   - Open for extension, closed for modification:
     - To add a new diagnostic algorithm (e.g. Deep Learning Transformer), implement `IDiagnosisStrategy` without modifying existing Bayesian or Rule-Based code!
     - To add a new notification channel (e.g. Microsoft Teams), implement `IObserver`.
3. **L - Liskov Substitution Principle (LSP):**
   - Derived classes must be completely substitutable for their base abstractions:
     - Any `IDiagnosisStrategy` instance can be passed to `DiagnosisContext` and executed transparently.
4. **I - Interface Segregation Principle (ISP):**
   - Clients should not be forced to depend on interfaces they do not use:
     - Separate interfaces for `IReadable`, `IExecutable`, and `IRollbackable` rather than a single monolithic interface.
5. **D - Dependency Inversion Principle (DIP):**
   - High-level modules should depend on abstractions, not concretions:
     - `InvestigationWorker` depends on the `IDiagnosisStrategy` abstraction rather than importing concrete `engine.py` directly.

---

## 3. Deep Dive: Strategy Pattern

### Concept(&&)Coding Interview Narrative
*"How do you design an extensible diagnostic engine where algorithms can be switched dynamically?"*

```mermaid
classDiagram
    class IDiagnosisStrategy {
        <<interface>>
        +diagnose(service, symptoms, logs, topology) dict
    }
    class BayesianDiagnosisStrategy {
        +diagnose() dict
    }
    class RuleBasedDiagnosisStrategy {
        +diagnose() dict
    }
    class AgenticDiagnosisStrategy {
        +diagnose() dict
    }
    class DiagnosisContext {
        -IDiagnosisStrategy strategy
        +set_strategy(strategy)
        +diagnose() dict
    }

    IDiagnosisStrategy <|.. BayesianDiagnosisStrategy
    IDiagnosisStrategy <|.. RuleBasedDiagnosisStrategy
    IDiagnosisStrategy <|.. AgenticDiagnosisStrategy
    DiagnosisContext o-- IDiagnosisStrategy
```

In [`nexus/patterns/strategy.py`](file:///c:/Users/enup1/OneDrive/Desktop/monitor-cli-main/monitor-cli-main/nexus/patterns/strategy.py):
```python
context = DiagnosisContext(BayesianDiagnosisStrategy())
result = context.diagnose(service="frontend", symptoms=symptoms)

# Switch dynamically to Rule-Based multi-hop traversal:
context.set_strategy(RuleBasedDiagnosisStrategy(multi_hop=True))
fallback_result = context.diagnose(service="frontend", symptoms=symptoms)
```

---

## 4. Deep Dive: Command Pattern with Undo History

### Concept(&&)Coding Interview Narrative
*"How do you implement an automated remediation engine with 1-click rollback capabilities?"*

In [`nexus/patterns/command.py`](file:///c:/Users/enup1/OneDrive/Desktop/monitor-cli-main/monitor-cli-main/nexus/patterns/command.py):
```python
class ICommand(ABC):
    @abstractmethod
    def execute(self) -> Any: ...
    @abstractmethod
    def undo(self) -> Any: ...

class RemediationInvoker:
    def __init__(self):
        self._history: list[ICommand] = []

    def execute_command(self, command: ICommand) -> Any:
        res = command.execute()
        self._history.append(command)
        return res

    def undo_last(self) -> Any:
        if not self._history:
            return None
        last_command = self._history.pop()
        return last_command.undo()
```
When an automated agent scales a pod (`ScaleReplicasCommand`), it captures the previous replica count. If health checks fail after remediation, `invoker.undo_last()` immediately rolls back to the previous replica count!

---

## 5. Deep Dive: State Pattern for Incident Lifecycle

### Concept(&&)Coding Interview Narrative
*"How do you model an Incident that transitions through Triggered -> Investigating -> ActionRequired -> Resolved?"*

In [`nexus/patterns/state.py`](file:///c:/Users/enup1/OneDrive/Desktop/monitor-cli-main/monitor-cli-main/nexus/patterns/state.py):
- Each state (`TriggeredState`, `InvestigatingState`, etc.) inherits from `IIncidentState`.
- `handle(machine, event)` defines valid transitions.
- Invalid transitions (e.g. trying to transition directly from `Triggered` to `Resolved` without investigation) are rejected cleanly without convoluted nested `if` statements!
