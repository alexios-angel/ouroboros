"""A small clause-learning satisfiability search.

Variables are positive integers and a literal is a variable or its negation.
The search is deterministic: it decides the free variable met most in recent
conflicts, the lowest number among equals, and gives it the value it last
had, false at first. The same clauses give the same answer and the same
model on every run.
It stops with `None` when its step budget is spent.
"""

from __future__ import annotations

import heapq


class Sat:
    def __init__(self) -> None:
        self.clauses: list[list[int]] = []
        self.count = 0
        self.empty = False
        # Clauses looked at by the last `solve`, which is what its budget counts.
        self.steps = 0

    def new(self) -> int:
        self.count += 1
        return self.count

    def add(self, clause: list[int]) -> None:
        """Add a clause. One with a literal and its negation is dropped."""
        seen = set(clause)
        if any(-literal in seen for literal in seen):
            return
        if not seen:
            self.empty = True
        self.clauses.append(sorted(seen, key=abs))

    def solve(self, budget: int) -> list[bool] | bool | None:
        """A truth value per variable (index 0 unused); False for none; None when spent."""
        self.steps = 0
        if self.empty:
            return False
        value: list[int] = [0] * (self.count + 1)  # 1 true, -1 false, 0 free
        level = [0] * (self.count + 1)
        reason: list[list[int] | None] = [None] * (self.count + 1)
        trail: list[int] = []
        marks: list[int] = []  # where each decision level starts on the trail
        watches: dict[int, list[list[int]]] = {}
        clauses = self.clauses

        def holds(literal: int) -> int:
            return value[literal] if literal > 0 else -value[-literal]

        def assign(literal: int, why: list[int] | None) -> None:
            value[abs(literal)] = 1 if literal > 0 else -1
            level[abs(literal)] = len(marks)
            reason[abs(literal)] = why
            trail.append(literal)

        for clause in clauses:
            if len(clause) == 1:
                if holds(clause[0]) < 0:
                    return False
                if holds(clause[0]) == 0:
                    assign(clause[0], clause)
            else:
                for literal in clause[:2]:
                    watches.setdefault(literal, []).append(clause)
        head = 0
        steps = 0
        activity = [0.0] * (self.count + 1)
        bump = 1.0
        phase = [False] * (self.count + 1)
        order = [(0.0, variable) for variable in range(1, self.count + 1)]
        conflicts = 0
        restart_at = 100
        while True:
            conflict: list[int] | None = None
            while head < len(trail) and conflict is None:
                false = -trail[head]
                head += 1
                watching = watches.get(false, [])
                keep: list[list[int]] = []
                for index, clause in enumerate(watching):
                    steps += 1
                    if clause[0] == false:
                        clause[0], clause[1] = clause[1], clause[0]
                    if holds(clause[0]) > 0:
                        keep.append(clause)
                        continue
                    for at in range(2, len(clause)):
                        if holds(clause[at]) >= 0:
                            clause[1], clause[at] = clause[at], clause[1]
                            watches.setdefault(clause[1], []).append(clause)
                            break
                    else:
                        keep.append(clause)
                        if holds(clause[0]) < 0:
                            conflict = clause
                            keep.extend(watching[index + 1 :])
                            break
                        assign(clause[0], clause)
                watches[false] = keep
            self.steps = steps
            if steps > budget:
                return None
            if conflict is not None:
                if not marks:
                    return False
                # Resolve back to the first point every path to the conflict passes through.
                learnt: list[int] = []
                seen: set[int] = set()
                open_here = 0
                clause = conflict
                at = len(trail) - 1
                pivot = 0
                while True:
                    for literal in clause:
                        variable = abs(literal)
                        if literal == pivot or variable in seen or level[variable] == 0:
                            continue
                        seen.add(variable)
                        if level[variable] == len(marks):
                            open_here += 1
                        else:
                            learnt.append(literal)
                    while abs(trail[at]) not in seen:
                        at -= 1
                    pivot = trail[at]
                    at -= 1
                    open_here -= 1
                    if open_here == 0:
                        break
                    why = reason[abs(pivot)]
                    assert why is not None
                    clause = why
                learnt.sort(key=lambda literal: (-level[abs(literal)], abs(literal)))
                for variable in sorted(seen):
                    activity[variable] += bump
                bump *= 1.05
                if bump > 1e100:
                    activity = [amount * 1e-100 for amount in activity]
                    bump *= 1e-100
                    order = [(-activity[v], v) for v in range(1, self.count + 1) if not value[v]]
                    heapq.heapify(order)
                conflicts += 1
                back = level[abs(learnt[0])] if learnt else 0
                learnt = [-pivot, *learnt]
                while len(marks) > back:
                    start = marks.pop()
                    for literal in trail[start:]:
                        variable = abs(literal)
                        phase[variable] = literal > 0
                        value[variable] = 0
                        heapq.heappush(order, (-activity[variable], variable))
                    del trail[start:]
                head = len(trail)
                if len(learnt) > 1:
                    clauses.append(learnt)
                    watches.setdefault(learnt[0], []).append(learnt)
                    watches.setdefault(learnt[1], []).append(learnt)
                assign(learnt[0], learnt)
                continue
            if conflicts >= restart_at and marks:
                # Start over from the top with what was learnt; the wait grows each time.
                restart_at = conflicts + (restart_at * 3) // 2
                for literal in trail[marks[0] :]:
                    variable = abs(literal)
                    phase[variable] = literal > 0
                    value[variable] = 0
                    heapq.heappush(order, (-activity[variable], variable))
                del trail[marks[0] :]
                marks.clear()
                head = len(trail)
            chosen = 0
            while order:
                amount, variable = heapq.heappop(order)
                if not value[variable] and -amount == activity[variable]:
                    chosen = variable
                    break
            if not chosen:
                if any(not state for state in value[1:]):
                    order = [(-activity[v], v) for v in range(1, self.count + 1) if not value[v]]
                    heapq.heapify(order)
                    continue
                return [state > 0 for state in value]
            marks.append(len(trail))
            assign(chosen if phase[chosen] else -chosen, None)
