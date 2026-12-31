//! What a function does with the addresses that it gets.
//!
//! An address is counted from a base: an argument, the stack, a place in the
//! data, what a call gives, or what is kept so many bytes past another base.
//! What a register holds is known where it holds the same on every way there.
//! For that the p-code is gone through as it is, before any function is raised.

use std::mem::take;
use std::ops::Range;

use ouro_core::Opcode::{
    Branch, CBranch, Call, CallInd, CallOther, Copy, IntAdd, IntSub, Load, Return, Store,
};
use ouro_sleigh::pcode::{CONST_SPACE, Op, Ops, Varnode};
use rustc_hash::FxHashMap;

use crate::acts::{Act, Base, Fields, Past};
use crate::body::{Body, Row};
use crate::ground::Job;
use crate::holders::{Holders, Part};
use crate::way::address_of;

mod held;

use held::Held;

/// Where the stack pointer, as it is when the function is called, is among the
/// bases.
const STACK: usize = 0;

/// No number up to this is taken for an address: nothing is ever put there.
const SMALL: u64 = 0xFFF;

impl Fields {
    /// Go through a function.
    pub fn found(body: &Body, job: Job<'_>) -> Self {
        let mut walk = Walk::new(body, job);
        walk.follow();
        walk.finish()
    }
}

/// What is known of a block.
#[derive(Clone, Default)]
struct Block {
    /// What is held where it starts. None where no way leads to.
    start: Option<Held>,
    /// Whether it has to be gone through.
    waits: bool,
    /// Which of the acts are its own.
    told: Range<usize>,
}

/// Goes through a function, and notes what it does with addresses.
struct Walk<'a> {
    job: Job<'a>,
    body: &'a Body,
    holders: &'a Holders,
    blocks: Vec<Block>,
    held: Held,
    /// The operations of the instruction at hand.
    ops: Option<Ops<'a>>,
    /// Its temporaries that hold an address.
    passing: Vec<(u64, Past)>,
    /// Whether it may have jumped over what comes next in it.
    may_skip: bool,
    bases: Vec<Base>,
    numbers: FxHashMap<Base, Past>,
    acts: Vec<(Past, Act)>,
}

/// The way through the blocks.
impl<'a> Walk<'a> {
    fn new(body: &'a Body, job: Job<'a>) -> Self {
        let holders = &job.ground.target.holders;
        let mut walk = Self {
            job,
            body,
            holders,
            blocks: vec![Block::default(); body.spans.len()],
            held: Held::nothing(),
            ops: None,
            passing: Vec::new(),
            may_skip: false,
            bases: Vec::new(),
            numbers: FxHashMap::default(),
            acts: Vec::new(),
        };
        walk.held.registers[holders.pointer()] = walk.counted_from(Base::Stack(0));
        for (index, register) in holders.arguments.iter().enumerate() {
            walk.held.registers[*register] = walk.counted_from(Base::Argument(index as u8));
        }
        walk
    }

    /// Go through the blocks until it is known what is held where each starts.
    /// The first that waits is always the next.
    fn follow(&mut self) {
        let Some(first) = self.block_at(self.job.entry) else {
            return;
        };
        self.brings_news(first);
        let mut block = first;
        while block < self.blocks.len() {
            let waits = take(&mut self.blocks[block].waits);
            let back = waits.then(|| self.go_through(block)).flatten();
            block = back.map_or(block + 1, |back| back.min(block + 1));
        }
    }

    /// Go through a block, and tell those after it. Gives the first of them
    /// that waits because of that.
    fn go_through(&mut self, block: usize) -> Option<usize> {
        self.held.set_to(self.blocks[block].start.as_ref()?);
        let begun = self.acts.len();
        let body = self.body;
        let start = body.index_of(body.spans[block].0)?;
        let next = body.spans.get(block + 1).map_or(u64::MAX, |span| span.0);
        let rows = body.rows[start..].iter();
        let mut last = None;
        for row in rows.take_while(|row| row.address < next) {
            self.step(row);
            last = Some(row);
        }
        self.blocks[block].told = begun..self.acts.len();
        self.go_on(last?)
    }

    /// Tell each block that control goes on to from the last instruction of one
    /// what is held on this way to it. Gives the first that waits because of
    /// that.
    fn go_on(&mut self, row: &Row) -> Option<usize> {
        let known = self.job.jumps.get(&row.address);
        let known = known.into_iter().flatten().copied();
        let named = self.body.ops_of(row).iter().filter_map(address_of);
        let next = row.falls.then(|| row.end());
        let all = next.into_iter().chain(named).chain(known);
        let mut first = None;
        for address in all {
            let block = self.block_at(address);
            let block = block.filter(|block| self.brings_news(*block));
            first = first.into_iter().chain(block).min();
        }
        first
    }

    fn block_at(&self, address: u64) -> Option<usize> {
        let spans = &self.body.spans;
        spans.binary_search_by_key(&address, |span| span.0).ok()
    }

    /// Tell a block what is held on this way to it. Says whether it has to be
    /// gone through because of that.
    fn brings_news(&mut self, block: usize) -> bool {
        let block = &mut self.blocks[block];
        let is_news = if let Some(start) = &mut block.start {
            start.join(&self.held)
        } else {
            block.start = Some(self.held.clone());
            true
        };
        block.waits |= is_news;
        is_news
    }

    /// What was noted when each block was gone through for the last time.
    fn finish(self) -> Fields {
        let told = self
            .blocks
            .into_iter()
            .flat_map(|block| &self.acts[block.told]);
        Fields::of(&self.bases, told.copied().collect())
    }
}

/// What one instruction does.
impl<'a> Walk<'a> {
    fn step(&mut self, row: &Row) {
        let ops = self.body.ops_of(row);
        self.ops = Some(ops);
        self.passing.clear();
        self.may_skip = false;
        for op in ops.iter() {
            self.take(op, row.address);
        }
    }

    fn take(&mut self, op: Op<'a>, address: u64) {
        let inputs = op.inputs;
        let word = self.holders.word;
        let is_wide = op.output.is_some_and(|place| place.size == word);
        let made = match op.opcode {
            Copy if is_wide => self.held_in(&inputs[0]),
            IntAdd | IntSub if is_wide => self.sum(op),
            Load => self.load(op),
            Store => return self.store(&inputs[1], &inputs[2]),
            Call | CallInd => return self.call(op, address),
            Branch | CBranch => return self.jump(op),
            Return => return self.give(),
            // The kernel gives its answer in a register.
            CallOther => return self.forget(self.job.ground.target.made_by(op).as_ref()),
            _ => None,
        };
        match (made, op.output) {
            (Some(made), Some(place)) => self.set(place, made),
            // Most operations end here.
            (_, place) => self.forget(place),
        }
    }

    /// Something that is no address is put into a place.
    fn forget(&mut self, place: Option<&Varnode>) {
        match place.map(|place| (place, self.holders.part(place))) {
            Some((_, Part::Register(number))) => self.held.registers[number] = None,
            Some((place, Part::Passing)) if !self.passing.is_empty() => {
                self.passing.retain(|one| one.0 != place.offset);
            }
            _ => {}
        }
    }

    /// The address that a place holds.
    fn held_in(&mut self, place: &Varnode) -> Option<Past> {
        match self.holders.part(place) {
            Part::Register(number) => {
                self.held.registers[number].filter(|_| self.holders.is_whole(place))
            }
            Part::Passing => {
                let mut passing = self.passing.iter();
                Some(passing.find(|one| one.0 == place.offset)?.1)
            }
            Part::Number => self.fixed(place.offset, place.size),
            Part::Memory => {
                let at = self.fixed(place.offset, self.holders.word)?;
                self.kept_at(at).filter(|_| self.holders.word == place.size)
            }
            Part::Other => None,
        }
    }

    /// A number that is the address of some data of the program.
    fn fixed(&mut self, number: u64, size: u32) -> Option<Past> {
        if size != self.holders.word || number <= SMALL {
            return None;
        }
        let segment = self.job.ground.program.segment_at(number)?;
        (!segment.executable).then(|| self.counted_from(Base::Fixed(number)))?
    }

    /// The address that is kept at another. Where nobody writes, it is the one
    /// that the loader puts there.
    fn kept_at(&mut self, at: Past) -> Option<Past> {
        let at = self.as_others_see(at)?;
        if let Base::Fixed(place) = self.bases[at.base()]
            && let Some(held) = self.job.ground.constant(place, self.holders.word)
        {
            return self.fixed(u64::try_from(held).ok()?, self.holders.word);
        }
        self.counted_from(Base::Kept(at))
    }

    /// An address is put into a place.
    fn set(&mut self, place: &Varnode, made: Past) {
        match self.holders.part(place) {
            Part::Register(number) => {
                let there = &mut self.held.registers[number];
                // What a jump may go over is there or not.
                *there = (!self.may_skip || *there == Some(made)).then_some(made);
            }
            Part::Passing => {
                self.forget(Some(place));
                self.passing.push((place.offset, made));
            }
            Part::Memory => {
                if let Some(at) = self.fixed(place.offset, self.holders.word) {
                    self.keep(at, made);
                }
            }
            Part::Number | Part::Other => {}
        }
    }

    /// The address that a sum or a difference makes.
    fn sum(&mut self, op: Op<'_>) -> Option<Past> {
        let (left, right) = (&op.inputs[0], &op.inputs[1]);
        let is_sum = op.opcode == IntAdd;
        let (at, by) = match self.held_in(left) {
            Some(at) => (at, right),
            None => (self.held_in(right).filter(|_| is_sum)?, left),
        };
        let by = (by.space == CONST_SPACE).then_some(by.offset as i64)?;
        at.and(if is_sum { by } else { by.wrapping_neg() })
    }

    /// Read from memory: give the address that is kept there.
    fn load(&mut self, op: Op<'_>) -> Option<Past> {
        let at = self.held_in(&op.inputs[1])?;
        let size = op.output?.size;
        let is_address = size == self.holders.word;
        if at.base() == STACK {
            return self.held.kept_at(at.more()).filter(|_| is_address);
        }
        self.note(at, Act::Read(size as u8, self.is_real()));
        is_address.then(|| self.kept_at(at))?
    }

    fn store(&mut self, address: &Varnode, value: &Varnode) {
        let Some(at) = self.held_in(address) else {
            return;
        };
        let what = self.held_in(value);
        if at.base() == STACK {
            self.held.forget((at.more(), value.size), self.holders.word);
            if let Some(what) = what.filter(|_| !self.may_skip) {
                self.held.keep(at.more(), what);
            }
            return;
        }
        self.note(at, Act::Write(value.size as u8, self.is_real()));
        if let Some(what) = what {
            self.keep(at, what);
        }
    }

    /// Note that an address is put at another.
    fn keep(&mut self, at: Past, what: Past) {
        if let Some(what) = self.as_others_see(what) {
            let when = u16::try_from(self.acts.len()).unwrap_or(u16::MAX);
            self.note(at, Act::Keep(when, what));
        }
    }

    /// Whether the instruction at hand has to do with registers for numbers
    /// with a fraction.
    fn is_real(&self) -> bool {
        let ops = self.ops.into_iter().flat_map(Ops::iter);
        let mut places = ops.flat_map(|op| op.output.into_iter().chain(op.inputs));
        places.any(|place| self.holders.is_real(place))
    }
}

/// What is noted.
impl Walk<'_> {
    /// The address of a base, which gets a number when it is met first.
    fn counted_from(&mut self, base: Base) -> Option<Past> {
        if let Some(at) = self.numbers.get(&base) {
            return Some(*at);
        }
        let at = Past::at(self.bases.len())?;
        self.bases.push(base);
        self.numbers.insert(base, at);
        Some(at)
    }

    /// An address as others may know it. Each on the stack and in the data is a
    /// base of its own, as what is there has nothing to do with what is beside
    /// it.
    fn as_others_see(&mut self, at: Past) -> Option<Past> {
        match self.bases[at.base()] {
            Base::Stack(_) => self.counted_from(Base::Stack(at.more())),
            Base::Fixed(start) => {
                let place = start.wrapping_add_signed(at.more().into());
                self.counted_from(Base::Fixed(place))
            }
            _ => Some(at),
        }
    }

    fn note(&mut self, at: Past, act: Act) {
        if let Some(at) = self.as_others_see(at) {
            self.acts.push((at, act));
        }
    }
}

/// What goes to other functions and comes from them.
impl Walk<'_> {
    /// A jump within the instruction may go over the rest of it. One to another
    /// function hands that the arguments.
    fn jump(&mut self, op: Op<'_>) {
        match address_of(op) {
            Some(target) => drop(self.hand_over(target)),
            None => self.may_skip = true,
        }
    }

    /// Note which addresses a function gets, if one is called at an address.
    /// Say which of those that are called it is.
    fn hand_over(&mut self, callee: u64) -> Option<u32> {
        let callee = self.body.calls.binary_search(&callee).ok()? as u32;
        for (index, register) in self.holders.arguments.iter().enumerate() {
            if let Some(at) = self.held.registers[*register] {
                self.note(at, Act::Hand(callee, index as u8));
            }
        }
        Some(callee)
    }

    fn call(&mut self, op: Op<'_>, address: u64) {
        let callee = (op.opcode == Call).then(|| op.inputs[0].offset);
        let callee = callee.and_then(|callee| self.hand_over(callee));
        self.forget_handed();
        for (register, is_kept) in self.held.registers.iter_mut().zip(&self.holders.kept) {
            *register = register.filter(|_| *is_kept);
        }
        let pop = self.job.ground.target.conventions.extra_pop;
        let pointer = &mut self.held.registers[self.holders.pointer()];
        *pointer = pointer.and_then(|at| at.and(pop));
        if let (Some(result), Some(callee)) = (self.holders.result, callee) {
            self.held.registers[result] = self.counted_from(Base::Given(callee, address));
        }
    }

    /// Forget what is on the stack where a function gets the address of: it
    /// may write there.
    fn forget_handed(&mut self) {
        let word = self.holders.word;
        for register in &self.holders.arguments {
            let at = self.held.registers[*register].filter(|at| at.base() == STACK);
            if let Some(at) = at {
                self.held.forget((at.more(), word), word);
            }
        }
    }

    /// Note which address the function gives back.
    fn give(&mut self) {
        let result = self.holders.result;
        if let Some(at) = result.and_then(|result| self.held.registers[result]) {
            self.note(at, Act::Give);
        }
    }
}

#[cfg(test)]
mod tests {
    use ouro_core::Opcode::{IntAnd, IntNotEqual, Return};
    use ouro_sleigh::pcode::PcodeOp;

    use super::*;
    use crate::ground::Jumps;
    use crate::testing::{body, ground, op};

    /// An address, as `arg0+8`, or `[arg0+8]+0` for what is kept there.
    fn place(fields: &Fields, at: Past) -> String {
        let base = match fields.bases[at.base()] {
            Base::Stack(more) => format!("stack{more:+}"),
            Base::Argument(index) => format!("arg{index}"),
            Base::Given(callee, call) => format!("given{callee}@{call:x}"),
            Base::Kept(at) => format!("[{}]", place(fields, at)),
            Base::Fixed(at) => format!("@{at:x}"),
        };
        format!("{base}{:+}", at.more())
    }

    fn told(code: &[Vec<PcodeOp>]) -> Vec<String> {
        told_beside(b"", code)
    }

    /// What a function in a program with these constants does with addresses, a
    /// line for each thing.
    fn told_beside(constants: &[u8], code: &[Vec<PcodeOp>]) -> Vec<String> {
        let (ground, jumps) = (ground(constants), Jumps::default());
        let body = body(&ground, &jumps, code);
        let fields = Fields::found(&body, ground.job(crate::testing::CODE, &jumps));
        let line = |(at, act): &(Past, Act)| {
            let what = match act {
                Act::Read(size, false) => format!("read {size}"),
                Act::Write(size, false) => format!("write {size}"),
                Act::Keep(_, what) => format!("keep {}", place(&fields, *what)),
                other => format!("{other:?}"),
            };
            format!("{} {what}", place(&fields, *at))
        };
        fields.acts.iter().map(line).collect()
    }

    fn call() -> Vec<PcodeOp> {
        vec![
            op(IntSub, "r20:8", "r20:8 #8:8"),
            op(Store, "", "#3:4 r20:8 #1004:8"),
            op(Call, "", "@1800:8"),
        ]
    }

    fn load(made: &str, register: &str, more: u64) -> Vec<PcodeOp> {
        vec![
            op(IntAdd, "u0:8", &format!("{register}:8 #{more:x}:8")),
            op(Load, made, "#3:4 u0:8"),
        ]
    }

    fn back() -> Vec<PcodeOp> {
        vec![op(Return, "", "r0:8")]
    }

    #[test]
    fn what_is_reached_through_an_argument_is_told() {
        let code = [
            vec![op(Copy, "r18:8", "r38:8")],
            load("r0:4", "r18", 8),
            load("r0:4", "r18", 8),
            call(),
            // The other argument is gone.
            vec![op(Store, "", "#3:4 r30:8 r0:8")],
            vec![
                op(IntAdd, "u0:8", "#10:8 r18:8"),
                op(Store, "", "#3:4 u0:8 r0:2"),
            ],
            vec![op(IntSub, "r18:8", "r18:8 #8:8")],
            load("r0:8", "r18", 0),
            vec![op(IntAdd, "r18:8", "r18:8 r0:8")],
            vec![op(Store, "", "#3:4 r18:8 r0:8")],
            back(),
        ];
        let wanted = [
            "arg0-8 read 8",
            "arg0+0 Hand(0, 0)",
            "arg0+8 read 4",
            "arg0+16 write 2",
            "arg1+0 Hand(0, 1)",
            "[arg0-8]+0 Give",
        ];
        assert_eq!(told(&code), wanted);
    }

    #[test]
    fn what_ways_do_not_agree_on_is_not_known() {
        let code = [
            vec![op(CBranch, "", "@100c:8 r38:1")],
            vec![op(Copy, "r18:8", "r38:8")],
            vec![op(Branch, "", "@1010:8")],
            vec![op(Copy, "r18:8", "r30:8")],
            load("r0:4", "r18", 8),
            load("r0:4", "r38", 0),
            back(),
        ];
        assert_eq!(told(&code), ["arg0+0 read 4"]);
        let put = |what: &str| vec![op(Store, "", &format!("#3:4 r20:8 {what}"))];
        let code = [
            put("r38:8"),
            vec![op(CBranch, "", "@100c:8 r38:1")],
            put("r30:8"),
            load("r18:8", "r20", 0),
            load("r0:4", "r18", 8),
            back(),
        ];
        assert_eq!(told(&code), [""; 0]);
    }

    #[test]
    fn what_changes_in_a_loop_is_not_told_by_its_first_round() {
        let code = [
            load("r0:4", "r38", 0),
            load("r0:4", "r30", 4),
            vec![op(IntAdd, "r38:8", "r38:8 #1:8")],
            vec![
                op(IntNotEqual, "u0:1", "r0:4 #0:4"),
                op(CBranch, "", "@1000:8 u0:1"),
            ],
            back(),
        ];
        assert_eq!(told(&code), ["arg1+4 read 4"]);
    }

    #[test]
    fn the_stack_keeps_an_address() {
        let push = vec![
            op(IntSub, "r20:8", "r20:8 #8:8"),
            op(Store, "", "#3:4 r20:8 r38:8"),
        ];
        let take = |made| load(made, "r20", 0);
        let code = [
            push.clone(),
            call(),
            take("r18:8"),
            load("r0:4", "r18", 4),
            back(),
        ];
        assert_eq!(
            told(&code),
            ["arg0+0 Hand(0, 0)", "arg0+4 read 4", "arg1+0 Hand(0, 1)"]
        );
        // The other function may have written there.
        let hand = vec![op(Copy, "r38:8", "r20:8")];
        let code = [
            push.clone(),
            hand,
            call(),
            take("r18:8"),
            load("r0:4", "r18", 4),
            back(),
        ];
        assert_eq!(told(&code), ["arg1+0 Hand(0, 1)", "stack-8+0 Hand(0, 0)"]);
        // Half of it is written over, or only half is taken.
        let half = vec![
            op(IntAdd, "u0:8", "r20:8 #4:8"),
            op(Store, "", "#3:4 u0:8 r0:4"),
        ];
        let read = load("r0:4", "r18", 4);
        let code = [push.clone(), half, take("r18:8"), read.clone(), back()];
        assert_eq!(told(&code), [""; 0]);
        let code = [push, take("r18:4"), read, back()];
        assert_eq!(told(&code), [""; 0]);
    }

    #[test]
    fn a_step_that_may_be_skipped_leaves_two_ways() {
        let skip = |from: &str| vec![op(CBranch, "", "#2:4 r0:1"), op(Copy, "r18:8", from)];
        let code = |from| {
            [
                vec![op(Copy, "r18:8", "r38:8")],
                skip(from),
                load("r0:4", "r18", 4),
                back(),
            ]
        };
        assert_eq!(told(&code("r38:8")), ["arg0+4 read 4"]);
        assert_eq!(told(&code("r30:8")), [""; 0]);
        let put = |what: &str| op(Store, "", &format!("#3:4 r20:8 {what}"));
        let code = [
            vec![put("r38:8")],
            vec![op(CBranch, "", "#2:4 r0:1"), put("r30:8")],
            load("r18:8", "r20", 0),
            load("r0:4", "r18", 4),
            back(),
        ];
        assert_eq!(told(&code), [""; 0]);
    }

    #[test]
    fn what_takes_the_place_of_an_address_is_none() {
        let code = [
            vec![op(Copy, "r0:8", "r38:8")],
            // The kernel gives its answer there.
            vec![op(CallOther, "", "#1:4")],
            load("r8:4", "r0", 4),
            // The last word on a temporary counts.
            vec![
                op(IntAdd, "u0:8", "r38:8 #8:8"),
                op(IntAdd, "u0:8", "r30:8 #10:8"),
                op(Load, "r8:4", "#3:4 u0:8"),
            ],
            back(),
        ];
        assert_eq!(told(&code), ["arg1+16 read 4"]);
    }

    #[test]
    fn a_place_in_the_data_is_an_address() {
        let put = |what: &str| vec![op(Store, "", &format!("#3:4 r38:8 {what}"))];
        // The first of the constants is an address too.
        let constants = [0x3010_u64, 0, 0].map(u64::to_le_bytes).concat();
        let code = [
            vec![op(Copy, "r18:8", "#2008:8")],
            load("r0:4", "r18", 0),
            put("#2010:8"),
            put("#2008:8"),
            // This is only half an address.
            put("@3008:4"),
            // Neither code nor a small number is data.
            put("#1000:8"),
            put("#20:8"),
            vec![op(Copy, "@3000:8", "r30:8")],
            vec![op(Copy, "r18:8", "@2000:8")],
            load("r0:4", "r18", 4),
            vec![op(Copy, "r18:8", "@3008:8")],
            load("r0:2", "r18", 8),
            back(),
        ];
        let wanted = [
            "arg0+0 write 4",
            "arg0+0 write 8",
            // In the order they are put there.
            "arg0+0 keep @2010+0",
            "arg0+0 keep @2008+0",
            "@2008+0 read 4",
            "[@3008+0]+8 read 2",
            "@3000+0 keep arg1+0",
            "@3014+0 read 4",
        ];
        assert_eq!(told_beside(&constants, &code), wanted);
    }

    #[test]
    fn what_is_kept_somewhere_can_be_an_address() {
        let code = [
            load("r18:8", "r38", 8),
            load("r0:4", "r18", 0x10),
            vec![op(Store, "", "#3:4 r18:8 r30:8")],
            call(),
            load("r8:1", "r0", 1),
            vec![op(IntAnd, "r18:8", "r18:8 #7:8")],
            load("r0:4", "r18", 0),
            back(),
        ];
        let wanted = [
            "arg0+0 Hand(0, 0)",
            "arg0+8 read 8",
            "arg1+0 Hand(0, 1)",
            "[arg0+8]+0 write 8",
            "[arg0+8]+0 keep arg1+0",
            "[arg0+8]+16 read 4",
            "given0@100c+1 read 1",
        ];
        assert_eq!(told(&code), wanted);
    }
}
