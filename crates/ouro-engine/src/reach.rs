//! What the registers hold in which functions hand values to one another.
//!
//! Each of them holds what the function found there, what it wrote, or what
//! some call left. Where ways meet it can be one of several. A program also
//! copies what it never set, as long as nobody looks at it: on one way a
//! register is set, on another it is as the last call left it, and after both
//! it is stored. So what a call left is its result for sure only where nothing
//! else can be in the register.

use ouro_core::Opcode::{
    self, Branch, BranchInd, CBranch, Call, CallInd, IntEqual, IntLess, IntNotEqual, IntSBorrow,
    IntSLess, IntSub, IntXor, Return, Store,
};
use ouro_sleigh::pcode::Op;
use smallvec::{SmallVec, smallvec};

use crate::body::{Body, Row};
use crate::ground::Job;
use crate::passing::{Passing, Registers};
use crate::way::{address_of, ops_away};

/// The register for a result, and the one for the upper half of a wide one.
pub(crate) const FIRST: u8 = 1;
pub(crate) const SECOND: u8 = 2;

/// Stands for a function that nobody knows.
const NOBODY: u32 = u32::MAX;

/// What goes to and fro between a function and one that it calls.
#[derive(Clone, Copy, Default, PartialEq, Eq, Debug)]
pub(crate) struct Use {
    /// The results that it reads where nothing else can be in the register.
    pub reads: u8,
    /// Those that it reads where the register can hold something else.
    pub may_read: u8,
    /// Those that it gives back to who called it, and nothing else.
    pub hands_on: u8,
    /// Those that it may give back.
    pub may_hand_on: u8,
    /// The registers for arguments that hold nothing but what a call left.
    pub unset: u8,
    /// Those that are as its own caller left them.
    pub handed: u8,
}

impl Use {
    /// What a function may do that goes to another through memory.
    pub const ANYTHING: Self = Self {
        reads: FIRST,
        may_read: 0,
        hands_on: FIRST | SECOND,
        may_hand_on: 0,
        unset: 0,
        handed: u8::MAX,
    };
}

/// What a function does with the registers that values are handed in.
#[derive(Clone, Default, Debug)]
pub(crate) struct Passed {
    /// The functions that it calls or jumps to, each once and the lowest
    /// address first.
    pub calls: Vec<(u64, Use)>,
    /// The arguments that it reads itself as its caller left them.
    pub reads: u8,
    /// Where the register for the upper half of a result goes straight into
    /// another call as an argument: whose result, and to whom.
    pub relays: Vec<(u64, u64)>,
}

impl Passed {
    pub fn of(body: &Body, job: Job<'_>) -> Self {
        let flow = Flow::of(body, job);
        flow.tell(&flow.settle())
    }
}

/// What an instruction does with the registers.
#[derive(Clone, Copy)]
enum Step {
    Read(Registers),
    /// It puts them on the stack, which need not be a use of them: they may
    /// only be kept there, or fill up the place.
    Push(Registers),
    Write(Registers),
    /// It writes them, but may jump over that.
    MayWrite(Registers),
    /// It calls the function of this number.
    Call(u32),
    /// It jumps there, which is a call whose result is given back.
    Leave(u32),
    Return,
    /// It goes on where nobody can follow.
    Lose,
}

impl Step {
    /// Do in one what the next step does too, if that only does the same with more
    /// registers. Says whether it is so.
    const fn takes_in(&mut self, next: Self) -> bool {
        match (self, next) {
            (Self::Read(all), Self::Read(more))
            | (Self::Push(all), Self::Push(more))
            | (Self::Write(all), Self::Write(more))
            | (Self::MayWrite(all), Self::MayWrite(more)) => {
                *all |= more;
                true
            }
            _ => false,
        }
    }
}

/// What the registers can hold at an instruction.
#[derive(Clone, Default)]
struct Held {
    /// Those that can be as the caller of the function left them.
    found: Registers,
    /// Those that the function can have written.
    written: Registers,
    /// The functions that can have left some as they are, each once.
    left: SmallVec<[(u32, Registers); 2]>,
}

impl Held {
    /// Take in what they can hold on another way. Says whether that is new.
    fn join(&mut self, other: &Self) -> bool {
        let before = (self.found, self.written);
        self.found |= other.found;
        self.written |= other.written;
        let mut is_new = before != (self.found, self.written);
        for (callee, registers) in &other.left {
            let known = self.left.iter_mut().find(|one| one.0 == *callee);
            if let Some(one) = known {
                is_new |= registers & !one.1 != 0;
                one.1 |= registers;
            } else {
                is_new = true;
                self.left.push((*callee, *registers));
            }
        }
        is_new
    }

    fn take(&mut self, step: Step, all: Registers) {
        match step {
            Step::Write(registers) => {
                self.found &= !registers;
                self.written |= registers;
                self.left.iter_mut().for_each(|one| one.1 &= !registers);
                self.left.retain(|one| one.1 != 0);
            }
            Step::MayWrite(registers) => self.written |= registers,
            Step::Call(callee) => {
                (self.found, self.written) = (0, 0);
                self.left = smallvec![(callee, all)];
            }
            Step::Read(_) | Step::Push(_) | Step::Leave(_) | Step::Return | Step::Lose => {}
        }
    }

    /// Those that can be as some call left them.
    fn left(&self) -> Registers {
        self.left.iter().fold(0, |all, one| all | one.1)
    }

    /// Those that can only be so.
    fn unset(&self) -> Registers {
        self.left() & !self.found & !self.written
    }

    /// Those that are as the caller of the function left them.
    const fn handed(&self) -> Registers {
        self.found & !self.written
    }

    /// The functions that can have left this register as it is.
    fn who_left(&self, register: Registers) -> impl Iterator<Item = u32> {
        let left = self.left.iter().filter(move |one| one.1 & register != 0);
        left.map(|one| one.0)
    }

    /// The function that must have left it so.
    fn only_one(&self, register: Registers) -> Option<u32> {
        let mut left = self.who_left(register);
        let first = left.next().filter(|_| self.unset() & register != 0)?;
        left.next().is_none().then_some(first)
    }
}

/// The steps of a function and how its blocks lead to one another.
struct Flow<'a> {
    job: Job<'a>,
    body: &'a Body,
    passing: &'a Passing,
    steps: Vec<Step>,
    /// The blocks that control goes on to, for one block after the other.
    next: Vec<u32>,
    /// For each block, where its part of `steps` ends, and that of `next`.
    ends: Vec<(usize, usize)>,
}

impl<'a> Flow<'a> {
    fn of(body: &'a Body, job: Job<'a>) -> Self {
        let mut flow = Self {
            job,
            body,
            passing: &job.ground.target.passing,
            steps: Vec::new(),
            next: Vec::new(),
            ends: Vec::new(),
        };
        for rows in body.blocks() {
            for row in rows {
                flow.step_through(row);
            }
            if let Some(last) = rows.last() {
                flow.go_on(last);
            }
            flow.ends.push((flow.steps.len(), flow.next.len()));
        }
        flow
    }

    fn callee(&self, address: u64) -> u32 {
        let index = self.body.calls.binary_search(&address);
        index.map_or(NOBODY, |index| index as u32)
    }

    /// Note what an instruction does.
    fn step_through(&mut self, row: &Row) {
        let ops = self.body.ops_of(row);
        let read_as = if self.is_push(row) {
            Step::Push
        } else {
            Step::Read
        };
        // What a jump within the instruction may go over need not happen.
        let mut jumped_over = 0;
        for (at, op) in ops.iter().enumerate() {
            let read = self.read_by(op);
            self.add(read_as(read), read);
            match op.opcode {
                Call => self
                    .steps
                    .push(Step::Call(self.callee(op.inputs[0].offset))),
                CallInd => self.steps.push(Step::Call(NOBODY)),
                Return => self.steps.push(Step::Return),
                _ => {
                    let made = self.job.ground.target.made_by(op);
                    let made = made.map_or(0, |made| self.passing.held_in(&made));
                    let is_sure = at >= jumped_over;
                    let write = if is_sure { Step::Write } else { Step::MayWrite };
                    self.add(write(made), made);
                }
            }
            if matches!(op.opcode, Branch | CBranch | BranchInd) {
                let to = ops_away(op).and_then(|away| at.checked_add_signed(away as isize));
                jumped_over = jumped_over.max(to.unwrap_or(ops.count()));
            }
        }
    }

    /// Note what an instruction does with some registers, if there are any.
    fn add(&mut self, step: Step, registers: Registers) {
        let start = self.ends.last().map_or(0, |ends| ends.0);
        let last = self.steps[start..].last_mut();
        if registers != 0 && !last.is_some_and(|last| last.takes_in(step)) {
            self.steps.push(step);
        }
    }

    /// Whether an instruction puts something on the stack and does no more.
    fn is_push(&self, row: &Row) -> bool {
        let ops = self.body.ops_of(row);
        let pointer = self.job.ground.target.conventions.pointer;
        let moves = |op: Op<'_>| {
            let made = op.output;
            made.is_some_and(|made| (made.space, made.offset) == (pointer.space, pointer.offset))
        };
        let does = |opcode: Opcode| ops.opcodes().any(|other| other == opcode);
        does(Store) && !does(Call) && !does(CallInd) && ops.iter().any(moves)
    }

    /// The registers that an operation reads.
    fn read_by(&self, op: Op<'_>) -> Registers {
        // What is taken from itself or compared with itself says nothing of it.
        let is_with_itself = matches!(
            op.opcode,
            IntXor | IntSub | IntEqual | IntNotEqual | IntLess | IntSLess | IntSBorrow
        );
        if is_with_itself && op.inputs[0] == op.inputs[1] {
            return 0;
        }
        let read = op.inputs.iter().map(|held| self.passing.held_in(held));
        read.fold(0, |all, one| all | one)
    }

    /// Note where control goes from the last instruction of a block.
    fn go_on(&mut self, row: &Row) {
        if row.falls {
            self.go_to(row.end());
        }
        let (body, job) = (self.body, self.job);
        for op in body.ops_of(row).iter() {
            if let Some(target) = address_of(op) {
                self.go_to(target);
            } else if op.opcode == BranchInd {
                match job.jumps.get(&row.address) {
                    Some(targets) => targets.iter().for_each(|to| self.go_to(*to)),
                    None => self.steps.push(Step::Lose),
                }
            }
        }
    }

    /// Note that control goes to an address from the block at hand.
    fn go_to(&mut self, address: u64) {
        if let Some(block) = self.block_at(address) {
            self.next.push(block as u32);
        } else if self.job.is_other_function(address) {
            self.steps.push(Step::Leave(self.callee(address)));
        } else {
            self.steps.push(Step::Lose);
        }
    }

    /// The block that starts at an address. Most often it is the one after that at hand.
    fn block_at(&self, address: u64) -> Option<usize> {
        let (spans, next) = (&self.body.spans, self.ends.len() + 1);
        if spans.get(next).is_some_and(|span| span.0 == address) {
            return Some(next);
        }
        spans.binary_search_by_key(&address, |span| span.0).ok()
    }

    /// The steps of a block, and the blocks after it.
    fn block(&self, index: usize) -> (&[Step], &[u32]) {
        let before = index.checked_sub(1).map_or((0, 0), |last| self.ends[last]);
        let end = self.ends[index];
        (&self.steps[before.0..end.0], &self.next[before.1..end.1])
    }

    /// What the registers can hold where a block ends, by what they can where
    /// it starts.
    fn after(&self, block: usize, mut held: Held) -> Held {
        for step in self.block(block).0 {
            held.take(*step, self.passing.all());
        }
        held
    }

    /// Find what the registers can hold where each block starts. None for a
    /// block that no way leads to.
    fn settle(&self) -> Vec<Option<Held>> {
        let mut found = vec![None; self.ends.len()];
        let entry = self.job.entry;
        let first = self.body.spans.binary_search_by_key(&entry, |span| span.0);
        let Ok(first) = first else {
            return found;
        };
        found[first] = Some(Held {
            found: self.passing.all(),
            ..Held::default()
        });
        let mut work = vec![first];
        while let Some(block) = work.pop() {
            let held = self.after(block, found[block].clone().unwrap_or_default());
            let next = self.block(block).1.iter().map(|next| *next as usize);
            work.extend(next.filter(|next| is_news(&mut found[*next], &held)));
        }
        found
    }

    /// Say what becomes of what the registers hold, by what they hold where
    /// each block starts.
    fn tell(&self, held: &[Option<Held>]) -> Passed {
        let mut told = Told {
            passing: self.passing,
            uses: vec![Use::default(); self.body.calls.len()],
            reads: 0,
            relays: Vec::new(),
            given: 0,
        };
        for (index, held) in held.iter().enumerate() {
            let Some(mut held) = held.clone() else {
                continue;
            };
            for step in self.block(index).0 {
                told.note(*step, &held);
                held.take(*step, self.passing.all());
            }
        }
        told.finish(&self.body.calls)
    }
}

/// Note what else the registers can hold where a block starts. Says whether
/// that was not known.
fn is_news(there: &mut Option<Held>, held: &Held) -> bool {
    let is_first = there.is_none();
    there.get_or_insert_default().join(held) || is_first
}

/// What was found of a function so far.
struct Told<'a> {
    passing: &'a Passing,
    /// For each function that it calls.
    uses: Vec<Use>,
    reads: Registers,
    relays: Vec<(u32, u32)>,
    /// The results that it gives and wrote itself.
    given: u8,
}

impl Told<'_> {
    fn note(&mut self, step: Step, held: &Held) {
        match step {
            Step::Read(registers) => {
                self.reads |= registers & held.handed() & !held.left();
                self.read(registers, held, true);
            }
            Step::Push(registers) => self.read(registers, held, false),
            Step::Call(callee) => self.call(callee, held),
            Step::Leave(callee) => {
                self.call(callee, held);
                if let Some(made) = self.uses.get_mut(callee as usize) {
                    made.hands_on = FIRST | SECOND;
                }
            }
            Step::Return => self.give_back(held),
            Step::Lose => self.read(self.passing.results[0], held, false),
            Step::Write(_) | Step::MayWrite(_) => {}
        }
    }

    /// Whose results are in these registers: who left each, which of its
    /// results that is, and whether nothing else can be there.
    fn results_in(&self, registers: Registers, held: &Held) -> SmallVec<[(u32, u8, bool); 4]> {
        let mut found = SmallVec::new();
        for (which, register) in [FIRST, SECOND].into_iter().zip(self.passing.results) {
            if registers & register != 0 {
                let only = held.only_one(register);
                let known = held.who_left(register).filter(|one| *one != NOBODY);
                found.extend(known.map(|one| (one, which, only == Some(one))));
            }
        }
        found
    }

    /// Note the results in registers that are read, or that only may be.
    fn read(&mut self, registers: Registers, held: &Held, is_read: bool) {
        for (callee, which, is_only) in self.results_in(registers, held) {
            let made = &mut self.uses[callee as usize];
            if is_read && is_only {
                made.reads |= which;
            } else {
                made.may_read |= which;
            }
        }
    }

    fn give_back(&mut self, held: &Held) {
        for (which, register) in [FIRST, SECOND].into_iter().zip(self.passing.results) {
            if held.written & register != 0 {
                self.given |= which;
            }
        }
        for (callee, which, is_sure) in self.results_in(Registers::MAX, held) {
            let made = &mut self.uses[callee as usize];
            let given = if is_sure {
                &mut made.hands_on
            } else {
                &mut made.may_hand_on
            };
            *given |= which;
        }
    }

    fn call(&mut self, callee: u32, held: &Held) {
        let arguments = self.passing.arguments;
        if let Some(made) = self.uses.get_mut(callee as usize) {
            made.unset |= (held.unset() & arguments) as u8;
            made.handed |= (held.handed() & arguments) as u8;
        }
        // A result can go straight into the call.
        for (giver, which, is_sure) in self.results_in(arguments, held) {
            if is_sure && which == FIRST {
                self.uses[giver as usize].reads |= FIRST;
            } else if is_sure && callee != NOBODY {
                self.relays.push((giver, callee));
            }
        }
    }

    fn finish(mut self, callees: &[u64]) -> Passed {
        // What it gives back on one way and has set on another may be there by
        // chance.
        for made in &mut self.uses {
            made.may_hand_on |= made.hands_on & self.given;
            made.hands_on &= !self.given;
        }
        self.relays.sort_unstable();
        self.relays.dedup();
        let relays = self.relays.iter();
        let address = |callee: u32| callees[callee as usize];
        Passed {
            calls: callees.iter().copied().zip(self.uses).collect(),
            reads: (self.reads & self.passing.arguments) as u8,
            relays: relays
                .map(|(giver, to)| (address(*giver), address(*to)))
                .collect(),
        }
    }
}

#[cfg(test)]
mod tests {
    use ouro_core::Opcode::{CallOther, Copy, IntAdd, IntZExt};
    use ouro_sleigh::pcode::PcodeOp;

    use super::*;
    use crate::ground::{Ground, Jumps};
    use crate::testing::{CODE, body, ground, op, target};

    /// Another function of the program, one that is none, and one further on.
    const OTHER: u64 = CODE + 0x800;
    const THIRD: u64 = 0x1900;

    /// A call that is handed both arguments as they were found.
    const CALLED: Use = Use {
        reads: 0,
        may_read: 0,
        hands_on: 0,
        may_hand_on: 0,
        unset: 0,
        handed: 3,
    };

    const READ: Use = Use {
        reads: FIRST,
        ..CALLED
    };

    const fn handing_on(hands_on: u8, may_hand_on: u8) -> Use {
        Use {
            hands_on,
            may_hand_on,
            ..CALLED
        }
    }

    fn call(address: u64) -> PcodeOp {
        op(Call, "", &format!("@{address:x}:8"))
    }

    fn back() -> PcodeOp {
        op(Return, "", "u0:8")
    }

    fn new() -> PcodeOp {
        op(Copy, "r0:8", "#1:8")
    }

    fn passed_in(ground: &Ground<'_>, code: &[&[PcodeOp]]) -> Passed {
        let jumps = Jumps::default();
        let body = body(ground, &jumps, code);
        Passed::of(&body, ground.job(CODE, &jumps))
    }

    /// What goes to and fro between a function with this code and those that it
    /// calls.
    fn uses(code: &[&[PcodeOp]]) -> Vec<Use> {
        let passed = passed_in(&ground(b""), code);
        assert!(passed.calls.is_sorted_by_key(|call| call.0));
        passed.calls.into_iter().map(|call| call.1).collect()
    }

    /// What a function does with the result of a call, after which it goes on
    /// with these instructions.
    fn after(code: &[&[PcodeOp]]) -> Use {
        let first: &[PcodeOp] = &[call(THIRD)];
        *uses(&[&[first], code].concat()).last().unwrap()
    }

    #[test]
    fn a_result_is_read_or_forgotten() {
        let news = [new(), op(Copy, "r10:8", "#1:8")];
        let read_it = [op(IntAdd, "r8:8", "r0:8 #1:8")];
        assert_eq!(after(&[&read_it, &news, &[back()]]), READ);
        assert_eq!(after(&[&news, &read_it, &[back()]]), CALLED);
        // The lowest byte alone counts, of either half.
        let low = [op(Copy, "r8:1", "r0:1"), op(Copy, "r8:1", "r11:1")];
        assert_eq!(after(&[&low, &news, &[back()]]), READ);
        let flag = [op(Copy, "r10:1", "#1:1"), op(IntAdd, "r8:4", "r10:4 #1:4")];
        assert_eq!(after(&[&flag, &news, &[back()]]), CALLED);
        // It may only be put aside where it is put on the stack.
        let push = [
            op(IntSub, "r20:8", "r20:8 #8:8"),
            op(Store, "", "#3:8 r20:8 r0:8"),
        ];
        let kept = Use {
            may_read: FIRST,
            ..CALLED
        };
        assert_eq!(after(&[&push, &news, &[back()]]), kept);
        let through = [push[0].clone(), push[1].clone(), op(CallInd, "", "r0:8")];
        assert_eq!(after(&[&through, &news, &[back()]]), READ);
    }

    #[test]
    fn what_is_taken_from_itself_is_not_asked_for() {
        let nought = [op(IntXor, "r0:8", "r0:8 r0:8")];
        assert_eq!(after(&[&nought, &[back()]]), handing_on(SECOND, 0));
        // Nor is it with the carry.
        let borrow = [
            op(IntLess, "r300:1", "r10:4 r10:4"),
            op(IntSub, "u0:4", "r10:4 r10:4"),
            op(IntSub, "r10:4", "u0:4 u8:4"),
            op(IntZExt, "r10:8", "r10:4"),
        ];
        assert_eq!(after(&[&borrow, &[back()]]), handing_on(FIRST, 0));
        // The kernel leaves its answer there.
        let entered = [op(CallOther, "", "#1:4")];
        assert_eq!(after(&[&entered, &[back()]]), handing_on(SECOND, 0));
    }

    #[test]
    fn a_result_is_handed_on() {
        let both = FIRST | SECOND;
        assert_eq!(after(&[&[back()]]), handing_on(both, 0));
        // It is that of the second function which is.
        let away = [op(Branch, "", "@1800:8")];
        let second = Use {
            unset: 3,
            handed: 0,
            ..handing_on(both, 0)
        };
        let first: &[PcodeOp] = &[call(THIRD)];
        assert_eq!(uses(&[first, &away]), [second, CALLED]);
        assert_eq!(uses(&[first, &[call(OTHER)], &[back()]]), [second, CALLED]);
        // What stands behind a jump may not happen, but what it goes to does.
        let over = op(CBranch, "", "#2:8 r8:1");
        let may = handing_on(SECOND, FIRST);
        assert_eq!(after(&[&[over.clone(), new()], &[back()]]), may);
        let away = op(CBranch, "", "@1008:8 r8:1");
        assert_eq!(after(&[&[away, new()], &[back()]]), may);
        let joined = [over, op(Copy, "r8:8", "#1:8"), new()];
        assert_eq!(after(&[&joined, &[back()]]), handing_on(SECOND, 0));
    }

    #[test]
    fn every_way_from_a_call_counts() {
        let test = [
            op(IntNotEqual, "u0:1", "r8:8 #0:8"),
            op(CBranch, "", "@1010:8 u0:1"),
        ];
        let read = [op(Copy, "r8:8", "r0:8")];
        let found = after(&[&test, &[new()], &[back()], &read, &[back()]]);
        // What it gives back itself at one end it may have by chance at the
        // other.
        let expected = Use {
            reads: FIRST,
            ..handing_on(SECOND, FIRST)
        };
        assert_eq!(found, expected);
        // It goes round and round.
        assert_eq!(after(&[&[op(Branch, "", "@1004:8")]]), CALLED);
        // Nobody knows where it goes.
        let lost = after(&[&[op(BranchInd, "", "r8:8")]]);
        assert_eq!((lost.reads, lost.may_read), (0, FIRST));
    }

    #[test]
    fn a_block_does_what_stands_in_it_and_no_more() {
        let away = [op(CBranch, "", "@100c:8 r8:1")];
        let upper = [op(Copy, "r10:8", "#1:8")];
        let found = after(&[&away, &[new()], &upper, &[back()]]);
        assert_eq!(found, handing_on(0, FIRST));
    }

    #[test]
    fn what_is_set_on_another_way_may_be_no_result() {
        let away = [op(CBranch, "", "@100c:8 r8:1")];
        let over = [op(Branch, "", "@1010:8")];
        let read = [op(Copy, "r8:8", "r0:8")];
        let code: [&[_]; 6] = [&away, &[call(THIRD)], &over, &[new()], &read, &[back()]];
        let expected = Use {
            may_read: FIRST,
            ..handing_on(0, FIRST | SECOND)
        };
        assert_eq!(uses(&code), [expected]);
        // Nor is it known whose result it is after two calls.
        let code: [&[_]; 6] = [
            &away,
            &[call(THIRD)],
            &over,
            &[call(OTHER)],
            &read,
            &[back()],
        ];
        assert_eq!(uses(&code), [expected; 2]);
    }

    #[test]
    fn an_argument_is_what_the_caller_left() {
        let reads = |first: &[PcodeOp], then: &[PcodeOp]| {
            let passed = passed_in(&ground(b""), &[first, then, &[back()]]);
            passed.reads
        };
        let nothing = [op(Copy, "r8:8", "#0:8")];
        let read_it = [op(Copy, "r8:8", "r38:8")];
        assert_eq!(reads(&nothing, &read_it), 1);
        assert_eq!(reads(&[op(Copy, "r38:8", "#1:8")], &read_it), 0);
        assert_eq!(reads(&[call(THIRD)], &read_it), 0);
        let push = [
            op(IntSub, "r20:8", "r20:8 #8:8"),
            op(Store, "", "#3:8 r20:8 r38:8"),
        ];
        assert_eq!(reads(&nothing, &push), 0);
    }

    #[test]
    fn a_call_is_handed_what_the_registers_hold() {
        let set = [op(Copy, "r38:8", "#1:8")];
        let called = |code: &[&[PcodeOp]]| {
            let made = uses(code)[0];
            (made.unset, made.handed)
        };
        let (other, third) = ([call(OTHER)], [call(THIRD)]);
        assert_eq!(called(&[&set, &other, &[back()]]), (0, 2));
        assert_eq!(called(&[&third, &other, &[back()]]), (3, 0));
        assert_eq!(called(&[&third, &set, &other, &[back()]]), (2, 0));
    }

    #[test]
    fn the_upper_half_can_go_straight_into_a_call() {
        let ground = || {
            let mut target = target();
            target.conventions.results[2] = target.conventions.integers[1];
            target.passing = Passing::of(&target.conventions);
            Ground {
                target: Box::leak(Box::new(target)),
                ..ground(b"")
            }
        };
        let code: [&[_]; 3] = [&[call(THIRD)], &[call(OTHER)], &[back()]];
        let passed = passed_in(&ground(), &code);
        assert_eq!(passed.relays, [(THIRD, OTHER)]);
        assert_eq!(passed.calls[1].1, CALLED);
        let new = [op(Copy, "r30:8", "#1:8")];
        let code: [&[_]; 4] = [code[0], &new, code[1], code[2]];
        assert_eq!(passed_in(&ground(), &code).relays, []);
    }
}
