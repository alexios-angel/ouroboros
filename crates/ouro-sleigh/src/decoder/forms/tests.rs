//! A small processor, of which every instruction is decoded in both ways.
//!
//! An instruction has two bytes: two bits that say what it does, the registers `a` and
//! `b` with three bits each, and a number `n`.
//!
//! ```text
//! 0   a = b + n                there is no register 6; sets a flag by the two halves of a
//! 1   a = b, or a = n          a bit of the context says which, set from the lowest bit
//! 2   a = mem; mem(2) = n; t = &mem      mem is memory at b, or for register 7 at next + n
//! 3   if (a == b) goto goal    next + n + a bit of the context, set from the lowest bit of a;
//!                              for b, register 7 has eight bytes and not four;
//!     a = the address          when n is 0x90; b picks one of four numbers for nothing
//! ```

use std::sync::Barrier;
use std::thread;

use ouro_core::Opcode;

use super::*;
use crate::image::SymbolId;
use crate::image::testing::{header, image};
use crate::pcode::PcodeOp;

const RAM: i64 = 1;
const REGISTER: i64 = 2;
const UNIQUE: i64 = 3;

/// Where the flag is that a sum sets, after all other registers.
const CARRY: u64 = 0x40;

/// The records of a language, one after the other.
struct Words(Vec<i64>);

impl Words {
    fn put(&mut self, record: &[i64]) -> i64 {
        self.0.extend(record);
        (self.0.len() - record.len()) as i64
    }

    /// A field of one byte.
    fn field(&mut self, byte: i64, signed: bool, shift: i64, mask: i64) -> i64 {
        let top = i64::from(63 - mask.leading_zeros());
        self.put(&[1, 1, signed.into(), byte, 1, shift, mask, top])
    }

    /// An operand that is one of eight registers, picked by a field. One of size zero is not
    /// there.
    fn register(&mut self, field: i64, sizes: [i64; 8]) -> [i64; 7] {
        let mut list = sizes;
        for (place, entry) in list.iter_mut().enumerate().filter(|(_, size)| **size != 0) {
            *entry = self.put(&[0, 1, 0, 0, REGISTER, 8 * place as i64, *entry]);
        }
        let list = self.put(&list);
        let is_filled = sizes.iter().all(|size| *size != 0);
        let symbol = self.put(&[1, is_filled.into(), field, 0, 8, list, 0]);
        [0, -1, 1, 0, symbol, 0, 0]
    }

    fn template(&mut self, labels: i64, result: i64, ops: &[Vec<i64>]) -> i64 {
        let mut template = vec![labels, result, ops.len() as i64];
        template.extend(ops.iter().flatten());
        self.put(&template)
    }

    /// A constructor, and what it changes in the context.
    fn constructor(&mut self, operands: &[[i64; 7]], changes: &[[i64; 5]], template: i64) -> i64 {
        let (count, change_count) = (operands.len() as i64, changes.len() as i64);
        let operands = self.put(operands.as_flattened());
        let changes = self.put(changes.as_flattened());
        let head = [2, -1, -1, count, operands];
        self.put(&[&head[..], &[change_count, changes, 0, 0, template]].concat())
    }

    /// A leaf of a decision tree: constructors with their patterns, which may be zero.
    fn leaf(&mut self, candidates: &[(i64, i64)]) -> i64 {
        let mut leaf = vec![2, candidates.len() as i64];
        for (constructor, pattern) in candidates {
            leaf.extend([*constructor, *pattern, 0, 0, 0, 0]);
        }
        self.put(&leaf)
    }

    /// An inner node: over bits of the first byte, or with `kind` one over bits of the context.
    fn branch(&mut self, kind: i64, shift: i64, children: &[i64]) -> i64 {
        let mask = children.len() as i64 - 1;
        self.put(&[&[kind, 0, 1, shift, mask], children].concat())
    }
}

/// The varnode that an operand is.
fn operand(index: i64) -> [i64; 6] {
    let tag = index << 16 | 1;
    [tag, 0, tag | 1 << 8, 0, tag | 2 << 8, 0]
}

/// The same with a size, and `plus` bytes further on.
fn part(index: i64, size: i64, plus: i64) -> [i64; 6] {
    let tag = index << 16 | 1;
    [tag, 0, tag | 3 << 8, plus, 0, size]
}

fn fixed(space: i64, offset: i64, size: i64) -> [i64; 6] {
    [7, space, 0, offset, 0, size]
}

fn op(opcode: Opcode, output: Option<[i64; 6]>, inputs: &[[i64; 6]]) -> Vec<i64> {
    let mut words = vec![
        opcode as i64,
        output.is_some().into(),
        inputs.len() as i64,
        0,
    ];
    words.extend(output.iter().flatten());
    words.extend(inputs.iter().flatten());
    words
}

/// What the instructions are made of.
struct Parts {
    a: [i64; 7],
    b: [i64; 7],
    /// The same without register 6, and with a longer register 7.
    most: [i64; 7],
    uneven: [i64; 7],
    number: [i64; 7],
    /// One of four numbers, for the first four values of `b`.
    few: [i64; 7],
    /// The number after the next address.
    near: [i64; 7],
    /// The same with bit 6 of the context, cut to 48 bits.
    goal: [i64; 7],
}

fn parts(words: &mut Words) -> Parts {
    let (a, b) = (words.field(0, false, 3, 7), words.field(0, false, 0, 7));
    let number = words.field(1, true, 0, 0xFF);
    let list = words.put(&[7, 70, 700, 7000]);
    let few = words.put(&[2, 1, b, 0, 4, list, 0]);
    let end = words.put(&[5]);
    let near = words.put(&[10, end, number]);
    let goal = goal(words, near);
    Parts {
        a: words.register(a, [4; 8]),
        b: words.register(b, [4; 8]),
        most: words.register(b, [4, 4, 4, 4, 4, 4, 0, 4]),
        uneven: words.register(b, [4, 4, 4, 4, 4, 4, 4, 8]),
        number: [0, -1, 2, 0, 0, number, 0],
        few: [0, -1, 1, 0, few, 0, 0],
        near: [0, -1, 2, 0, 0, near, 0],
        goal: [0, -1, 2, 0, 0, goal, 0],
    }
}

/// The expression of `Parts::goal`.
fn goal(words: &mut Words, near: i64) -> i64 {
    let (bit, wide) = (
        words.put(&[2, 0, 6, 1, 0]),
        words.put(&[3, 0xFFFF_FFFF_FFFF]),
    );
    let sum = words.put(&[10, near, bit]);
    words.put(&[15, sum, wide])
}

/// An operand that a decision tree picks.
fn below(tree: i64) -> [i64; 7] {
    [0, -1, 2, tree, 0, 0, 0]
}

/// Memory at register `b`, or for register 7 near the instruction.
fn memory(words: &mut Words, parts: &Parts) -> i64 {
    // The handle of what is at the address that operand zero is.
    let pointer = [1, 0, 1 | 1 << 8, 0, 0, 4];
    let handle = words.put(&[&[7, RAM, 0, 4], &pointer[..], &[7, UNIQUE, 0, 0x100]].concat());
    let handed_on = words.template(0, handle, &[]);
    let [at_register, near] = [parts.b, parts.near].map(|operand| {
        let constructor = words.constructor(&[operand], &[], handed_on);
        words.leaf(&[(constructor, 0)])
    });
    let mut leaves = [at_register; 8];
    leaves[7] = near;
    words.branch(0, 0, &leaves)
}

fn sum(words: &mut Words, parts: &Parts) -> i64 {
    let temporary = fixed(UNIQUE, 0x80, 4);
    let inputs = [operand(1), part(2, 4, 0)];
    let carry = fixed(REGISTER, CARRY as i64, 1);
    let halves = [part(0, 2, 0), part(0, 2, 2)];
    let ops = [
        op(Opcode::IntCarry, Some(carry), &halves),
        op(Opcode::IntAdd, Some(temporary), &inputs),
        op(Opcode::Copy, Some(operand(0)), &[temporary]),
    ];
    let template = words.template(0, 0, &ops);
    let sum = words.constructor(&[parts.a, parts.most, parts.number], &[], template);
    words.leaf(&[(sum, 0)])
}

/// Register `b` or the number, by bit 5 of the context.
fn register_or_number(words: &mut Words, parts: &Parts) -> i64 {
    // Each hands on its only operand.
    let handle = [1, 0, 1 | 2 << 8, 0, 0, 0, 1 | 1 << 8, 0, 0, 0, 0, 0, 0, 0];
    let handle = words.put(&handle);
    let handed_on = words.template(0, handle, &[]);
    let leaves = [parts.b, parts.number].map(|operand| {
        let constructor = words.constructor(&[operand], &[], handed_on);
        words.leaf(&[(constructor, 0)])
    });
    words.branch(1, 5, &leaves)
}

fn choice(words: &mut Words, parts: &Parts) -> i64 {
    let tree = register_or_number(words, parts);
    let (lowest, always) = (words.field(0, false, 0, 1), words.put(&[3, 1]));
    let changes = [[0, 1 << 5, 0, 5, lowest], [0, 1 << 9, 0, 9, always]];
    let copy = op(Opcode::Copy, Some(operand(0)), &[part(1, 4, 0)]);
    let template = words.template(0, 0, &[copy]);
    let choice = words.constructor(&[parts.a, below(tree)], &changes, template);
    words.leaf(&[(choice, 0)])
}

fn load_and_store(words: &mut Words, parts: &Parts) -> i64 {
    let tree = memory(words, parts);
    let address = [7, 0, 1 << 16 | 1 | 1 << 8, 0, 0, 8];
    let ops = [
        op(Opcode::Copy, Some(operand(0)), &[operand(1)]),
        op(Opcode::Copy, Some(part(1, 2, 2)), &[part(2, 2, 0)]),
        op(Opcode::Copy, Some(fixed(UNIQUE, 0x90, 8)), &[address]),
    ];
    let template = words.template(0, 0, &ops);
    let operands = [parts.a, below(tree), parts.number];
    let both = words.constructor(&operands, &[], template);
    words.leaf(&[(both, 0)])
}

fn jump(words: &mut Words, parts: &Parts) -> i64 {
    let flag = fixed(UNIQUE, 0x80, 1);
    let is_equal = op(Opcode::IntEqual, Some(flag), &[operand(0), operand(1)]);
    let goal = [7, RAM, 2 << 16 | 1 | 1 << 8, 0, 0, 4];
    let ops = [is_equal, op(Opcode::CBranch, None, &[goal, flag])];
    let template = words.template(0, 0, &ops);
    let bit = words.field(0, false, 3, 1);
    let operands = [parts.a, parts.uneven, parts.goal];
    let jump = words.constructor(&operands, &[[0, 1 << 6, 0, 6, bit]], template);
    let special = own_address(words, parts);
    let pattern = words.put(&[1, 1, 0xFF00_0000, 0x9000_0000]);
    words.leaf(&[(special, pattern), (jump, 0)])
}

fn own_address(words: &mut Words, parts: &Parts) -> i64 {
    let address = [7, 0, 2, 0, 0, 4];
    let copy = op(Opcode::Copy, Some(operand(0)), &[address]);
    let template = words.template(0, 0, &[copy]);
    words.constructor(&[parts.a, parts.few], &[], template)
}

fn processor() -> Image {
    let mut words = Words(header());
    let parts = parts(&mut words);
    let kinds = [
        sum(&mut words, &parts),
        choice(&mut words, &parts),
        load_and_store(&mut words, &parts),
        jump(&mut words, &parts),
    ];
    let root = words.branch(0, 6, &kinds);
    let masks = words.put(&[-1, 0xFFFF_FFFF, 0xFFFF, 0xFFFF_FFFF]);
    let spaces = [RAM, 4, UNIQUE, 0x1000_0000, 0xFF, 4, masks, root];
    words.0[5..13].copy_from_slice(&spaces);
    image(words.0, "")
}

type Decoded = Result<(u32, Vec<PcodeOp>), Stop>;

/// A small processor of which one register is a flag: the one at this place.
fn forms_with(flag: u64) -> Forms {
    let flag = Varnode {
        space: REGISTER as u32,
        size: 1,
        offset: flag,
    };
    Forms::new(processor(), Context(0), vec![flag])
}

fn with_forms(forms: &Forms, data: &[u8], address: u64) -> Decoded {
    needed_for(ALL_FLAGS, forms, (data, address))
}

/// The p-code of an instruction as far as it is needed for some flags.
fn needed_for(wanted: Flags, forms: &Forms, place: (&[u8], u64)) -> Decoded {
    let mut ops = Pcode::default();
    let found = forms.read(place.0, place.1, &mut ops)?;
    if let Some(form) = found.form.filter(|_| ops.count() == 0) {
        forms.fill((form, wanted), place, &mut ops);
    }
    Ok((found.length, ops.all().iter().map(PcodeOp::from).collect()))
}

fn without(forms: &Forms, data: &[u8], address: u64) -> Decoded {
    let mut ops = Pcode::default();
    let length = forms.decode((data, address), &mut ops)?;
    Ok((length, ops.all().iter().map(PcodeOp::from).collect()))
}

#[test]
fn what_makes_a_flag_that_nobody_reads_is_left_out() {
    // How many operations are made of an instruction, and which flags are wanted before it.
    let made = |forms: &Forms, data: [u8; 2], wanted| {
        let place = (&data[..], 0x40);
        let ops = needed_for(wanted, forms, place).map_or(0, |(_, ops)| ops.len());
        let form = forms.form_of(place).expect("a form").0;
        (ops, forms.wanted_before(form, wanted))
    };
    let (sum, jump) = ([0x0A, 1], [0xC8, 1]);
    let forms = forms_with(CARRY);
    assert_eq!(made(&forms, sum, ALL_FLAGS), (3, !1));
    assert_eq!(made(&forms, sum, 0b10), (2, 0b10));
    assert_eq!(made(&forms, jump, 0b10), (2, 0b10));
    // Where any register can be the flag, nobody can tell what reads it.
    assert_eq!(made(&forms_with(8), sum, 0), (3, ALL_FLAGS));
}

#[test]
fn what_a_step_looks_up_may_be_any_flag() {
    let form = Form {
        length: 2,
        heads: SmallVec::new(),
        varnodes: SmallVec::new(),
        fields: Fields::default(),
        steps: Box::new([Step::Entry(SymbolId(0))]),
        needs: Needs::everything(),
    };
    assert_eq!(forms_with(CARRY).needs_of(&form), Needs::everything());
}

#[test]
fn every_instruction_comes_out_as_without_forms() {
    let forms = forms_with(CARRY);
    let empty = forms.bytes();
    for number in 0..=u16::MAX {
        let (data, address) = (number.to_be_bytes(), 0xFFFF_F000 + 5 * u64::from(number));
        for data in [&data[..], &data[..1]] {
            let right = without(&forms, data, address);
            assert_eq!(with_forms(&forms, data, address), right, "{data:x?}");
            assert!(right.is_err() || forms.has_form(data));
        }
    }
    // A sum has one form for each of the registers that are there. There is one for each
    // value of the bit, and one for each kind of memory. A jump has one for each register,
    // whose sizes differ, with each value of the bit; and 0x90 has one for each number.
    let count = 7 + 2 + 2 + (8 * 2 + 4);
    assert_eq!(forms.learned.load(Ordering::Relaxed), count);
    assert!(forms.bytes() >= empty + count * size_of::<Form>());
}

#[test]
fn only_what_is_more_than_a_field_takes_steps() {
    let forms = forms_with(CARRY);
    // A sum, and a copy. Then memory near the instruction, of which the second address is
    // cut to 32 bits both before and after two is added. A jump, and the address.
    let instructions = [[0x0A, 1], [0x4A, 1], [0x87, 1], [0xC8, 1], [0xC8, 0x90]];
    let counts = instructions.map(|data| {
        with_forms(&forms, &data, 0x40).expect("an instruction");
        let known = forms.table.find(first_bytes(&data));
        let form = known.and_then(|(_, form)| form.as_ref()).expect("a form");
        (form.fields.list.len(), form.steps.is_empty())
    });
    let expected = [(3, true), (2, true), (4, false), (1, false), (1, false)];
    assert_eq!(counts, expected);
}

#[test]
fn threads_that_learn_a_form_at_once_get_the_same_of_it() {
    const THREADS: usize = 4;
    let forms = forms_with(CARRY);
    let together = Barrier::new(THREADS);
    let decode_all = || {
        let instructions = (0..=u8::MAX).map(|first| {
            together.wait();
            with_forms(&forms, &[first, 0x12], 0x40)
        });
        instructions.collect::<Vec<_>>()
    };
    let right: Vec<_> = (0..=u8::MAX)
        .map(|first| without(&forms, &[first, 0x12], 0x40))
        .collect();
    let made = thread::scope(|scope| {
        let threads = [(); THREADS].map(|()| scope.spawn(decode_all));
        threads.map(|thread| thread.join().expect("a thread that ends"))
    });
    assert!(made.iter().all(|made| *made == right));
}
