"""Several threads of one program, run in turn so that a run always replays the same way.

Each thread is a machine with registers and a stack of its own over memory
all of them share. They take turns in the order they were started, each for
a fixed number of instructions, so nothing here depends on timing. One step
budget covers all of them together.
"""

from __future__ import annotations

from ouroboros.analysis.session import Analysis
from ouroboros.emulation.vm import BUDGET, STOPPED, VM, Value

# How many instructions a thread runs before the next one has its turn.
TURN = 32
# Where the first thread's stack starts, and how far apart the stacks are.
STACK_TOP = 0x7FFF_0000_0000
STACK_GAP = 0x10_0000
FINISHED = "finished"


class Threads:
    __slots__ = ("_left", "analysis", "budget", "ended", "threads", "turn", "where")

    def __init__(self, analysis: Analysis, budget: int = 200_000, turn: int = TURN) -> None:
        self.analysis = analysis
        self.budget = budget
        self.turn = turn
        self.threads: list[VM] = []
        # Where each thread goes on from, and why it ended once it has.
        self.where: list[int] = []
        self.ended: list[str | None] = []
        self._left = 0

    def start(self, entry: int, argument: Value = None, like: VM | None = None) -> VM:
        """Start a thread at `entry` with one argument. It shares the memory of `like`."""
        if like is None:
            vm = VM(self.analysis)
            vm.trust_writable = True
        else:
            vm = like.thread()
        conventions = self.analysis.conventions
        vm.set_register(conventions.stack_pointer, STACK_TOP - STACK_GAP * len(self.threads))
        registers = conventions.default.integer_arguments
        if registers:
            vm.set_register(registers[0], argument)
        vm.on_call = self._call
        vm.pre.append(self._count)
        self.threads.append(vm)
        self.where.append(entry)
        self.ended.append(None)
        return vm

    def _count(self, vm: VM, address: int) -> bool:
        self._left -= 1
        return self._left >= 0

    def _call(self, vm: VM, callee: Value) -> bool:
        """Start a thread when the call is one of the profile's creators; step over any call."""
        analysis = self.analysis
        conventions = analysis.conventions
        registers = conventions.default.integer_arguments
        function = analysis.program.function_at(callee) if callee is not None else None
        abi = analysis.abi
        made = None
        if function is not None and abi is not None:
            made = abi.creators.get(function.thunk or function.name)
        if made is not None and made[1] == "thread" and made[0] + 1 < len(registers):
            entry = vm.get_register(registers[made[0]])
            if entry is not None:
                self.start(entry, vm.get_register(registers[made[0] + 1]), vm)
        # ponytail: a call is not followed into its callee; what it returns
        # and the registers it may change become unknown.
        for name in registers:
            vm.set_register(name, None)
        if conventions.default.integer_result:
            vm.set_register(conventions.default.integer_result, 0 if made else None)
        if conventions.default.extra_pop:
            pointer = vm.get_register(conventions.stack_pointer)
            if pointer is not None:
                vm.set_register(conventions.stack_pointer, pointer + conventions.default.extra_pop)
        return True

    def run(self) -> list[str]:
        """Run every thread to its end or until the budget is spent. Gives why each ended."""
        spent = 0
        while spent < self.budget and any(state is None for state in self.ended):
            for index in range(len(self.threads)):
                if self.ended[index] is not None:
                    continue
                vm = self.threads[index]
                before = vm.steps
                vm.budget = vm.steps + (self.budget - spent)
                self._left = self.turn
                state = vm.run(self.where[index])
                spent += vm.steps - before
                if state == STOPPED and self._left < 0:
                    # Its turn is over; it goes on from here next time.
                    self.where[index] = vm.pc
                else:
                    self.ended[index] = FINISHED if state == "return" else state
                if spent >= self.budget:
                    break
        return [state or BUDGET for state in self.ended]
