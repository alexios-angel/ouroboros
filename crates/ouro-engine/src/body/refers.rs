//! The addresses that the instructions of a function name.

use ouro_core::Opcode;
use ouro_ir::objects::Reference;
use ouro_sleigh::pcode::{CONST_SPACE, Op, Varnode};
use rayon::prelude::*;

use super::{Body, Row};
use crate::ground::Ground;

/// No number up to this is taken for an address: nothing is ever put there.
const SMALL: u64 = 0xFFF;

/// What the instructions of a function refer to.
#[derive(Default, Debug)]
pub(crate) struct Refers {
    /// The addresses of data, each with whether the instruction has it written
    /// in itself, as it has any other number.
    pub data: Vec<(u64, bool)>,
    /// The pages that an instruction makes the address of, for another to add
    /// to.
    pub pages: Vec<u64>,
}

impl Body {
    /// The addresses in the program that its instructions name, each once, and
    /// what they do with it.
    pub fn names(&self, ground: &Ground<'_>) -> Vec<Reference> {
        self.names_in(&self.rows, ground)
    }

    /// The same for what stands after its calls that never come back.
    pub fn names_beyond(&self, ground: &Ground<'_>) -> Vec<Reference> {
        self.names_in(&self.beyond, ground)
    }

    fn names_in(&self, rows: &[Row], ground: &Ground<'_>) -> Vec<Reference> {
        let rows = self.naming(rows, ground);
        let mut names: Vec<_> = rows.flat_map(|row| self.named_in(row, ground)).collect();
        names.sort_unstable_by_key(|named| named.address);
        join_same(&mut names);
        names
    }

    /// Those of some instructions that may name an address. Most don't, and that is quickly
    /// seen.
    fn naming<'a>(&'a self, rows: &'a [Row], ground: &Ground<'_>) -> impl Iterator<Item = &'a Row> {
        let ram = ground.target.machine.ram;
        let may_be_one = move |held: &Varnode| held.space == ram || is_large(held);
        let varnodes = |row: &Row| self.ops_of(row).varnodes();
        rows.iter()
            .filter(move |row| varnodes(row).iter().any(may_be_one))
    }

    /// The addresses in the program that an instruction names. Where the program
    /// can be put anywhere, what the instruction has written in itself is only
    /// a number: an address would be another with each place.
    fn named_in(&self, row: &Row, ground: &Ground<'_>) -> impl Iterator<Item = Reference> {
        let named = self.ops_of(row).iter().flat_map(|op| named_by(op, ground));
        let (address, length, moves) = (row.address, row.length as usize, ground.moves());
        named.filter(move |named| {
            let bytes = || ground.program.bytes_at(address).get(..length);
            !moves || !bytes().is_some_and(|bytes| is_written(bytes, named.address))
        })
    }

    /// The addresses of data that its instructions name, and the pages they
    /// make the address of. The former lists are forgotten.
    pub fn refer(&self, ground: &Ground<'_>, refers: &mut Refers) {
        refers.data.clear();
        refers.pages.clear();
        let has_pages = ground.has_pages();
        for row in self.naming(&self.rows, ground) {
            let mut named = self.named_in(row, ground).filter(is_data).peekable();
            if named.peek().is_none() {
                continue;
            }
            let bytes = ground.program.bytes_at(row.address);
            let bytes = bytes.get(..row.length as usize).unwrap_or_default();
            let named = named.map(|named| named.address);
            if has_pages && makes_page(bytes) {
                refers.pages.extend(named);
            } else {
                refers
                    .data
                    .extend(named.map(|address| (address, is_written(bytes, address))));
            }
        }
    }
}

/// Whether a number an operation works with is never an address: it says
/// which bits are left, how far they move or how often something is taken.
const fn only_counts(opcode: Opcode) -> bool {
    use Opcode::{IntAnd, IntDiv, IntLeft, IntMult, IntOr, IntRem, IntRight, IntXor};
    use Opcode::{IntSDiv, IntSRem, IntSRight};
    matches!(
        opcode,
        IntAnd
            | IntOr
            | IntXor
            | IntLeft
            | IntRight
            | IntSRight
            | IntMult
            | IntDiv
            | IntSDiv
            | IntRem
            | IntSRem
    )
}

/// Whether something is a number that can be an address. One of one or two bytes can't.
const fn is_large(held: &Varnode) -> bool {
    held.space == CONST_SPACE && held.size > 2 && held.offset > SMALL
}

/// The addresses in the program that an operation names.
fn named_by(op: Op<'_>, ground: &Ground<'_>) -> impl Iterator<Item = Reference> {
    let (ram, word) = (
        ground.target.machine.ram,
        ground.target.machine.pointer_size,
    );
    let goes = matches!(op.opcode, Opcode::Branch | Opcode::CBranch | Opcode::Call);
    let may_be_one = !only_counts(op.opcode);
    let read = op.inputs.iter().map(|held| (held, 0));
    let held = read.chain(op.output.map(|held| (held, held.size)));
    let held = held.filter(move |(held, _)| held.space == ram || may_be_one && is_large(held));
    let held = held.filter(|(held, _)| ground.program.segment_at(held.offset).is_some());
    held.map(move |(held, written)| {
        let is_reached = held.space == ram;
        let is_taken = !is_reached && held.size == word;
        Reference {
            address: held.offset,
            is_taken: is_taken && !goes,
            is_reached: is_reached && !goes,
            written,
        }
    })
}

/// Whether an instruction with these bytes has an address written in itself,
/// as it has any other number.
fn is_written(bytes: &[u8], address: u64) -> bool {
    let low = (address as u32).to_le_bytes();
    bytes.windows(low.len()).any(|held| held == low)
}

/// Whether an address is one of data, and not only of where control goes.
const fn is_data(named: &Reference) -> bool {
    named.is_taken || named.is_reached
}

/// Make those of a list that name the same address one. They are next to each
/// other.
fn join_same(names: &mut Vec<Reference>) {
    names.dedup_by(|later, first| {
        let is_same = later.address == first.address;
        if is_same {
            join(first, later);
        }
        is_same
    });
}

/// What all of these do with the address that they name.
pub(crate) fn joined(same: &[Reference]) -> Reference {
    let mut all = same[0];
    for one in same {
        join(&mut all, one);
    }
    all
}

/// Note what is done with an address besides.
fn join(named: &mut Reference, other: &Reference) {
    named.is_taken |= other.is_taken;
    named.is_reached |= other.is_reached;
    named.written = named.written.max(other.written);
}

/// Add the names of one list to another. Both name each address once, the
/// lowest first.
pub(crate) fn add_names(names: &mut Vec<Reference>, others: &[Reference]) {
    let place = |other: &Reference| names.binary_search_by_key(&other.address, |one| one.address);
    let places: Vec<_> = others.par_iter().map(place).collect();
    let mut new = Vec::new();
    for (other, place) in others.iter().zip(places) {
        match place {
            Ok(at) => join(&mut names[at], other),
            Err(at) => new.push((at, *other)),
        }
    }
    let mut end = names.len();
    names.extend(new.iter().map(|(_, other)| *other));
    // The last goes to its place first, and what comes after it moves up.
    for (before, (at, other)) in new.iter().enumerate().rev() {
        names.copy_within(*at..end, at + before + 1);
        names[at + before] = *other;
        end = *at;
    }
}

/// Whether an instruction of `AArch64` is `adrp`, which makes the address of a
/// page.
fn makes_page(bytes: &[u8]) -> bool {
    let word = bytes.first_chunk().map(|word| u32::from_le_bytes(*word));
    word.is_some_and(|word| word & 0x9F00_0000 == 0x9000_0000)
}

#[cfg(test)]
mod tests {
    use ouro_core::Opcode::{Branch, CBranch, Call, Copy, IntAdd, IntAnd, Return};

    use super::*;
    use crate::ground::Jumps;
    use crate::testing::{
        CODE, CONSTANTS, body, ground, ground_in_parts, ground_with, named, op, put,
    };

    #[test]
    fn it_names_the_addresses_in_the_program() {
        let (ground, jumps) = (ground(&[0; 64]), Jumps::default());
        let code = [
            op(Copy, "r0:8", "#2010:8"),
            op(Copy, "r0:4", "@2020:4"),
            op(Copy, "@2020:4", "#2030:4"),
            op(Copy, "r0:2", "#2000:2"),
            op(Copy, "r0:8", "#9000:8"),
            op(Copy, "@2010:8", "r0:8"),
            op(Call, "", "@1900:8"),
            op(Return, "", "r0:8"),
        ];
        let body = body(&ground, &jumps, &[&code]);
        let named = |address, is_taken, is_reached, written| Reference {
            address,
            is_taken,
            is_reached,
            written,
        };
        let names = [
            named(0x1900, false, false, 0),
            named(CONSTANTS + 0x10, true, true, 8),
            named(CONSTANTS + 0x20, false, true, 4),
            // It is no whole address, but where a table may end.
            named(CONSTANTS + 0x30, false, false, 0),
        ];
        assert_eq!(body.names(&ground), names);
    }

    /// Those of the addresses 0 to 5 that have their bit set here.
    fn those(bits: u64, name: impl Fn(u64) -> Reference) -> Vec<Reference> {
        let chosen = (0..6).filter(|address| bits >> address & 1 == 1);
        chosen.map(name).collect()
    }

    #[test]
    fn names_are_added_as_if_all_were_put_in_order_again() {
        let taken = |address| Reference {
            is_taken: true,
            written: address as u32,
            ..named(address)
        };
        let reached = |address| Reference {
            is_reached: true,
            written: 3,
            ..named(address)
        };
        for (one, other) in (0..64).flat_map(|one| (0..64).map(move |other| (one, other))) {
            let (mut names, others) = (those(one, taken), those(other, reached));
            let mut expected = [&names[..], &others].concat();
            expected.sort_by_key(|named| named.address);
            join_same(&mut expected);
            add_names(&mut names, &others);
            assert_eq!(names, expected);
        }
        // One that both have is all that either says of it.
        let mut names = vec![taken(5)];
        add_names(&mut names, &[reached(5)]);
        let both = Reference {
            is_reached: true,
            ..taken(5)
        };
        assert_eq!(names, [both]);
    }

    #[test]
    fn what_stands_after_a_call_that_never_comes_back_names_addresses_too() {
        let ends = op(Call, "", "@1900:8");
        let code = [
            op(CBranch, "", "@1014:8 r38:1"),
            ends.clone(),
            op(Copy, "r0:8", "#2010:8"),
            op(Branch, "", "@101c:8"),
            // Nothing leads here.
            op(Copy, "r0:8", "#2030:8"),
            ends,
            op(Return, "", "r0:8"),
            op(Copy, "r0:8", "#2020:8"),
            op(Return, "", "r0:8"),
        ];
        let code = code.map(|op| [op]);
        let named_in = |mut ground: Ground<'_>| {
            let (ends, jumps) = (std::iter::once(0x1900), Jumps::default());
            ground.functions.end_with(&ends.collect());
            let mut body = body(&ground, &jumps, &code);
            body.look_beyond(ground.job(CODE, &jumps));
            assert_eq!(body.rows.len(), 3, "none of it is code of the function");
            assert!(!body.comes_back());
            let names = [body.names(&ground), body.names_beyond(&ground)];
            names.map(|names| names.iter().map(|one| one.address).collect::<Vec<_>>())
        };
        let own = vec![CODE + 0x14, 0x1900];
        let mut beyond = vec![CODE + 0x1C, CONSTANTS + 0x10, CONSTANTS + 0x20];
        assert_eq!(named_in(ground(&[0; 64])), [own.clone(), beyond.clone()]);
        // A part that a compiler moved away is looked at with its function.
        beyond.pop();
        let ground = ground_in_parts(&[0; 64], &[(CODE + 0x1C, CODE + 0x24)]);
        assert_eq!(named_in(ground), [own, beyond]);
    }

    #[test]
    fn a_mask_is_no_address() {
        let (ground, jumps) = (ground(&[0; 64]), Jumps::default());
        let code = [
            op(IntAnd, "r0:8", "r0:8 #2010:8"),
            op(IntAnd, "r0:8", "r0:8 @2020:8"),
            op(IntAdd, "r0:8", "r0:8 #2030:8"),
            op(Return, "", "r0:8"),
        ];
        let names = body(&ground, &jumps, &[&code]).names(&ground);
        let named: Vec<_> = names.iter().map(|one| one.address).collect();
        // It may be read from one.
        assert_eq!(named, [CONSTANTS + 0x20, CONSTANTS + 0x30]);
    }

    #[test]
    fn where_a_program_can_be_put_anywhere_no_address_is_written_in_the_code() {
        // Both numbers are addresses in it. The first instruction is that number.
        let names = |movable| {
            let base = if movable { 0x10_0000 } else { 0 };
            let (one, other) = (base + CONSTANTS + 0x10, base + CONSTANTS + 0x20);
            let ground = ground_with(&(one as u32).to_le_bytes(), &[0; 64], movable);
            let take = |address| [op(Copy, "r0:8", &format!("#{address:x}:8"))];
            let code = [take(one), take(other), [op(Return, "", "r0:8")]];
            put(&ground, &[(base + CODE, &code)]);
            let (mut body, jumps) = (Body::default(), Jumps::default());
            body.follow(ground.job(base + CODE, &jumps));
            let names = body.names(&ground);
            let names: Vec<u64> = names.iter().map(|named| named.address - base).collect();
            let mut refers = Refers::default();
            body.refer(&ground, &mut refers);
            assert_eq!(refers.data.len(), names.len());
            names
        };
        assert_eq!(names(false), [CONSTANTS + 0x10, CONSTANTS + 0x20]);
        assert_eq!(names(true), [CONSTANTS + 0x20]);
    }

    #[test]
    fn it_refers_to_data_and_not_to_code() {
        let (ground, jumps) = (ground(&[0; 0x40]), Jumps::default());
        let code = [
            op(Copy, "r0:8", "#2010:8"),
            op(Copy, "r0:4", "@2020:4"),
            op(Call, "", "@1900:8"),
            op(Return, "", "r0:8"),
        ];
        let body = body(&ground, &jumps, &[&code]);
        let mut refers = Refers::default();
        refers.data.push((0, true));
        body.refer(&ground, &mut refers);
        // The instruction, which is all zeros, has none of them in itself.
        let data = [(CONSTANTS + 0x10, false), (CONSTANTS + 0x20, false)];
        assert_eq!(refers.data, data);
        assert!(refers.pages.is_empty());
    }

    #[test]
    fn the_first_of_two_steps_names_a_page() {
        // `adrp x0, 0x1000`, `adr x0, 0x4` and what is no instruction.
        assert!(makes_page(&0xb000_0000_u32.to_le_bytes()));
        assert!(!makes_page(&0x1000_0020_u32.to_le_bytes()));
        assert!(!makes_page(&[0, 0, 0x90]));
    }
}
