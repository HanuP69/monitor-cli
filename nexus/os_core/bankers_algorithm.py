"""Banker's Algorithm for deadlock avoidance.

Implements the safety algorithm and the resource-request algorithm for a
system with multiple resource types.  A state is safe iff there exists an
ordering of all processes (a *safe sequence*) in which every process can
obtain its remaining need from the currently available resources plus the
resources held by previously finished processes.
"""

from __future__ import annotations

from typing import Any, Sequence


def _to_matrix(value, processes: int, resources: int) -> list[list[int]]:
    if value is None:
        return [[0] * resources for _ in range(processes)]
    if isinstance(value, (list, tuple)):
        # Allow a flat list or a list of rows.
        if value and isinstance(value[0], (list, tuple)):
            return [list(row) for row in value]
        # flat
        flat = list(value)
        if len(flat) == processes * resources:
            return [flat[i * resources:(i + 1) * resources] for i in range(processes)]
    raise ValueError("could not interpret matrix input")


class BankersAlgorithm:
    def __init__(
        self,
        available: Sequence[int] | None = None,
        max_demand: Sequence[Any] | None = None,
        allocation: Sequence[Any] | None = None,
        *,
        max_claim: Sequence[Any] | None = None,
        allocation_matrix: Sequence[Any] | None = None,
        max_matrix: Sequence[Any] | None = None,
        max: Sequence[Any] | None = None,
        alloc: Sequence[Any] | None = None,
        processes: int | None = None,
        resources: int | None = None,
    ):
        # Accept the common alias names used in textbooks.
        if max is not None:
            max_demand = max
        if max_claim is not None:
            max_demand = max_claim
        if max_matrix is not None:
            max_demand = max_matrix
        if alloc is not None:
            allocation = alloc
        if allocation_matrix is not None:
            allocation = allocation_matrix

        if available is None:
            available = []
        self.available = list(available)

        if processes is None:
            processes = len(max_demand) if max_demand is not None else len(allocation) if allocation is not None else 0
        if resources is None:
            if self.available:
                resources = len(self.available)
            elif max_demand is not None and isinstance(max_demand, (list, tuple)) and max_demand:
                first = max_demand[0]
                resources = len(first) if isinstance(first, (list, tuple)) else 1
            elif allocation is not None and isinstance(allocation, (list, tuple)) and allocation:
                first = allocation[0]
                resources = len(first) if isinstance(first, (list, tuple)) else 1
            else:
                resources = 0

        if not self.available:
            self.available = [0] * resources

        self.processes = processes
        self.resources = resources
        self.max_demand = _to_matrix(max_demand, processes, resources)
        self.allocation = _to_matrix(allocation, processes, resources)
        self._validate()

    def _validate(self) -> None:
        if len(self.available) != self.resources:
            raise ValueError("available vector has the wrong length")
        for matrix in (self.max_demand, self.allocation):
            if len(matrix) != self.processes:
                raise ValueError("matrix has the wrong number of rows")
            for row in matrix:
                if len(row) != self.resources:
                    raise ValueError("matrix row has the wrong length")
        for i in range(self.processes):
            for j in range(self.resources):
                if self.allocation[i][j] > self.max_demand[i][j]:
                    raise ValueError("allocation cannot exceed max demand")

    @property
    def need(self) -> list[list[int]]:
        return [
            [self.max_demand[i][j] - self.allocation[i][j] for j in range(self.resources)]
            for i in range(self.processes)
        ]

    def need_matrix(self) -> list[list[int]]:
        return self.need

    def safe_sequence(self) -> list[int] | None:
        """Return a safe sequence of process indices, or None if unsafe."""
        available = list(self.available)
        allocation = [row[:] for row in self.allocation]
        need = self.need
        finished = [False] * self.processes
        sequence: list[int] = []

        # Keep scanning until no more process can finish.
        progressed = True
        while len(sequence) < self.processes and progressed:
            progressed = False
            for i in range(self.processes):
                if finished[i]:
                    continue
                if all(need[i][j] <= available[j] for j in range(self.resources)):
                    # Process i can finish: release its allocation.
                    for j in range(self.resources):
                        available[j] += allocation[i][j]
                    finished[i] = True
                    sequence.append(i)
                    progressed = True

        if len(sequence) == self.processes:
            return sequence
        return None

    def is_safe(self) -> bool:
        return self.safe_sequence() is not None

    def is_safe_state(self) -> bool:
        return self.is_safe()

    def request(self, process: int, request: Sequence[int]) -> bool:
        return self.request_resources(process, request)

    def request_resources(self, process: int, request: Sequence[int]) -> bool:
        """Try to grant a request. Returns True and updates state if safe."""
        request = list(request)
        if len(request) != self.resources:
            raise ValueError("request has the wrong length")
        # Basic legality checks.
        if any(request[j] > self.need[process][j] for j in range(self.resources)):
            return False
        if any(request[j] > self.available[j] for j in range(self.resources)):
            return False

        # Tentatively allocate.
        for j in range(self.resources):
            self.available[j] -= request[j]
            self.allocation[process][j] += request[j]
        safe = self.is_safe()
        if not safe:
            # Roll back.
            for j in range(self.resources):
                self.available[j] += request[j]
                self.allocation[process][j] -= request[j]
        return safe

    # Convenience aliases.
    def check_safety(self) -> tuple[bool, list[int] | None]:
        seq = self.safe_sequence()
        return seq is not None, seq


# Module-level helpers for a functional style.
def bankers_safe_state(available, max_demand, allocation) -> bool:
    return BankersAlgorithm(available=available, max_demand=max_demand, allocation=allocation).is_safe()


def safe_sequence(available, max_demand, allocation) -> list[int] | None:
    return BankersAlgorithm(available=available, max_demand=max_demand, allocation=allocation).safe_sequence()


def bankers_algorithm(available, max_demand, allocation):
    return BankersAlgorithm(available=available, max_demand=max_demand, allocation=allocation)


BankerAlgorithm = BankersAlgorithm
BankersAlgorithmSolver = BankersAlgorithm


__all__ = [
    "BankersAlgorithm",
    "BankerAlgorithm",
    "BankersAlgorithmSolver",
    "bankers_safe_state",
    "safe_sequence",
    "bankers_algorithm",
]
