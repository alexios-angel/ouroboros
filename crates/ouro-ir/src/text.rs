//! A function as text, in the generic form of MLIR.
//!
//! [`write`] gives what `mlir-opt --mlir-print-op-generic` prints, but for
//! the comments it puts after a label, so whatever reads MLIR can read a
//! function. [`read`] takes that, what xDSL prints, and the short forms of
//! the branches and of `func.func`, which are easier to write in a test:
//!
//! ```text
//! func.func @f() {
//!   %n = "pcode.input"() <{varnode = #pcode.varnode<"register", 56, 8>}> : () -> i64
//!   cf.br ^turn(%n : i64)
//! ^turn(%m: i64):
//!   "pcode.return"(%m) : (i64) -> ()
//! }
//! ```
//!
//! A type is an integer or `index`. The text has the names of the address
//! spaces, and a function their numbers, so both ways need the names.

mod grammar;
mod read;
#[cfg(test)]
mod tests;
mod tokens;

use std::fmt::Write as _;

pub(crate) use read::read;

use crate::attribute::{Attr, Attributes, Name};
use crate::function::{BlockId, Function, INDEX, OpId, RegionId, TypeId, ValueId};
use crate::kinds::{Does, Kind};
use crate::place::Place;
use ouro_core::number::{Number, low_ones};

/// The name of the space that the slots of the stack frame are in.
const STACK: &str = "stack";

/// The name an operation has in the text.
fn name_of(kind: &Kind) -> String {
    match kind {
        Kind::Compute(opcode) => format!("pcode.{}", opcode.name().to_lowercase()),
        Kind::Open(held) => held.name.to_string(),
        Kind::Foreign(held) => format!("python.class_{}", held.class),
        known => known.name().unwrap_or_default().to_owned(),
    }
}

/// `function` as text. `spaces` are the names of the address spaces, by
/// their numbers.
pub(crate) fn write(function: &Function, name: &str, spaces: &[Name]) -> String {
    let mut writer = Writer {
        function,
        spaces,
        names: Names::of(function),
        out: String::new(),
    };
    writer.out += "\"func.func\"() <{function_type = () -> (), sym_name = ";
    writer.quoted(name);
    writer.out += "}> (";
    writer.region(RegionId::TOP, 0);
    writer.out += ") : () -> ()\n";
    writer.out
}

/// What each value and each block goes by.
#[derive(Default)]
struct Names {
    values: rustc_hash::FxHashMap<ValueId, String>,
    blocks: rustc_hash::FxHashMap<BlockId, usize>,
    /// How many names were given: to arguments of first blocks, which are
    /// called `%arg0`, and to all else.
    arguments: u32,
    others: u32,
}

impl Names {
    /// Name everything in the order MLIR does: what is in a region, and then
    /// what is in the regions its operations hold, the last of them first.
    fn of(function: &Function) -> Self {
        let mut names = Self::default();
        let mut left = vec![RegionId::TOP];
        while let Some(region) = left.pop() {
            for (index, block) in function.blocks_of(region).enumerate() {
                names.name_block(function, block, index, &mut left);
            }
        }
        names
    }

    /// Name a block and what is in it, and add the regions its operations
    /// hold to `left`.
    fn name_block(
        &mut self,
        function: &Function,
        block: BlockId,
        index: usize,
        left: &mut Vec<RegionId>,
    ) {
        self.blocks.insert(block, index);
        for argument in &function[block].args {
            self.name_argument(*argument, index == 0);
        }
        for op in function.ops_of(block) {
            self.name_results(function, op);
            left.extend(&function[op].regions);
        }
    }

    fn name_argument(&mut self, argument: ValueId, is_of_first: bool) {
        let (word, number) = if is_of_first {
            ("arg", &mut self.arguments)
        } else {
            ("", &mut self.others)
        };
        self.values.insert(argument, format!("%{word}{number}"));
        *number += 1;
    }

    /// Several results have one name, and each its place after it.
    fn name_results(&mut self, function: &Function, op: OpId) {
        let number = self.others;
        let several = function[op].results > 1;
        for (index, value) in function.results(op).enumerate() {
            let name = if several {
                format!("%{number}#{index}")
            } else {
                format!("%{number}")
            };
            self.values.insert(value, name);
        }
        self.others += u32::from(function[op].results > 0);
    }
}

/// Puts what is between two others, for every item but the first.
macro_rules! listed {
    ($writer:ident, $items:expr, $item:pat => $write:expr) => {
        for (index, $item) in $items.into_iter().enumerate() {
            if index > 0 {
                $writer.out += ", ";
            }
            $write;
        }
    };
}

struct Writer<'a> {
    function: &'a Function,
    spaces: &'a [Name],
    names: Names,
    out: String,
}

impl Writer<'_> {
    fn line(&mut self, depth: usize) {
        self.out.extend(std::iter::repeat_n("  ", depth));
    }

    fn region(&mut self, region: RegionId, depth: usize) {
        let function = self.function;
        self.out += "{\n";
        for (index, block) in function.blocks_of(region).enumerate() {
            let held = &function[block];
            let is_led_to = function.branches_to(block).next().is_some();
            // MLIR has no first block that a branch leads to, but a function
            // as decoded may begin with a loop.
            if index > 0 || is_led_to || !held.args.is_empty() || held.first_op.is_none() {
                self.line(depth);
                self.label(block);
            }
            for op in function.ops_of(block) {
                self.line(depth + 1);
                self.op(op, depth + 1);
            }
        }
        self.line(depth);
        self.out.push('}');
    }

    fn label(&mut self, block: BlockId) {
        self.block(block);
        let arguments = &self.function[block].args;
        if !arguments.is_empty() {
            self.out.push('(');
            listed!(self, arguments, argument => {
                self.value(*argument);
                self.out += ": ";
                self.ty(self.function[*argument].ty);
            });
            self.out.push(')');
        }
        self.out += ":\n";
    }

    fn op(&mut self, op: OpId, depth: usize) {
        let held = &self.function[op];
        self.results(op);
        let _ = write!(self.out, "\"{}\"(", name_of(&held.kind));
        listed!(self, &held.operands, value => self.value(*value));
        self.out.push(')');
        if !held.successors.is_empty() {
            self.out.push('[');
            listed!(self, &held.successors, block => self.block(*block));
            self.out.push(']');
        }
        self.carried(op);
        if !held.regions.is_empty() {
            self.out += " (";
            listed!(self, &held.regions, region => self.region(*region, depth));
            self.out.push(')');
        }
        self.noted(op);
        self.signature(op);
        self.out.push('\n');
    }

    fn results(&mut self, op: OpId) {
        let count = self.function[op].results;
        if count == 0 {
            return;
        }
        let name = self.names.values[&self.function[op].first_result].clone();
        let (name, _) = name.split_once('#').unwrap_or((&name, ""));
        self.out += name;
        if count > 1 {
            let _ = write!(self.out, ":{count}");
        }
        self.out += " = ";
    }

    /// What an operation carries, in the order of the names.
    fn carried(&mut self, op: OpId) {
        let mut held = self.function[op].kind.properties();
        if held.is_empty() {
            return;
        }
        held.sort_by(|one, other| one.0.cmp(&other.0));
        self.out += " <";
        self.dictionary(&held, Some(op));
        self.out.push('>');
    }

    /// What the text says of an operation besides: the address it came from,
    /// and what one that no table knows does.
    fn noted(&mut self, op: OpId) {
        let held = &self.function[op];
        let mut noted = Attributes::new();
        if let Some(at) = held.at {
            noted.push(("at".into(), Attr::Address(at)));
        }
        if let Kind::Open(open) = &held.kind
            && open.does != Does::Acts
        {
            noted.push(("does".into(), Attr::Text(open.does.name().into())));
        }
        if !noted.is_empty() {
            self.out.push(' ');
            self.dictionary(&noted, None);
        }
    }

    fn dictionary(&mut self, held: &Attributes, op: Option<OpId>) {
        self.out.push('{');
        listed!(self, held, (name, attr) => {
            self.out += name;
            if *attr != Attr::Unit {
                self.out += " = ";
                self.attr(attr, op);
            }
        });
        self.out.push('}');
    }

    fn signature(&mut self, op: OpId) {
        let held = &self.function[op];
        self.out += " : (";
        listed!(self, &held.operands, value => self.ty(self.function[*value].ty));
        self.out += ") -> ";
        if held.results == 1 {
            return self.ty(self.function[held.first_result].ty);
        }
        self.out.push('(');
        listed!(self, self.function.results(op), value => self.ty(self.function[value].ty));
        self.out.push(')');
    }

    fn value(&mut self, value: ValueId) {
        match self.names.values.get(&value) {
            Some(name) => self.out += name,
            // What a step left unfinished is still worth looking at.
            None => self.out += "%erased",
        }
    }

    fn block(&mut self, block: BlockId) {
        let _ = match self.names.blocks.get(&block) {
            Some(index) => write!(self.out, "^bb{index}"),
            None => write!(self.out, "^erased"),
        };
    }

    fn ty(&mut self, ty: TypeId) {
        let _ = match self.function.widths[ty.index()] {
            INDEX => write!(self.out, "index"),
            width if width > 0 => write!(self.out, "i{width}"),
            _ => write!(self.out, "!python.type_{}", ty.index()),
        };
    }

    /// One attribute. A number that says nothing of its width is as wide as
    /// what `op` makes.
    fn attr(&mut self, attr: &Attr, op: Option<OpId>) {
        let _ = match attr {
            Attr::Unit => write!(self.out, "unit"),
            Attr::Number { value, bits } => {
                let bits = bits.or_else(|| self.bits_of_result(op)).unwrap_or(64);
                self.out += &signed(*value, bits);
                Ok(())
            }
            Attr::Int(held) => write!(self.out, "{held} : i64"),
            Attr::Address(held) => write!(self.out, "{held} : ui64"),
            Attr::Text(held) => {
                self.quoted(held);
                Ok(())
            }
            Attr::Place(place) => {
                self.place(*place);
                Ok(())
            }
            Attr::List(held) => {
                self.out.push('[');
                listed!(self, held, attr => self.attr(attr, op));
                self.out.push(']');
                Ok(())
            }
            Attr::Counts(held) => write!(self.out, "array<i32{}>", numbers(held)),
            Attr::Ints(held) => write!(self.out, "array<i64{}>", numbers(held)),
            Attr::Other(held) => write!(self.out, "{held}"),
        };
    }

    fn bits_of_result(&self, op: Option<OpId>) -> Option<u32> {
        let made = &self.function[self.function[op?].first_result];
        u32::try_from(self.function.widths[made.ty.index()]).ok()
    }

    fn place(&mut self, place: Place) {
        let Place {
            space,
            offset,
            size,
        } = place;
        let name = self.spaces.get(space as usize).map_or(STACK, |name| name);
        let _ = write!(self.out, "#pcode.varnode<\"{name}\", ");
        let _ = match place.stack_offset() {
            Some(offset) => write!(self.out, "{offset}, {size}>"),
            None => write!(self.out, "{offset}, {size}>"),
        };
    }

    fn quoted(&mut self, text: &str) {
        self.out.push('"');
        for byte in text.bytes() {
            match byte {
                b'\\' => self.out += "\\\\",
                b' '..=b'~' if byte != b'"' => self.out.push(char::from(byte)),
                _ => {
                    let _ = write!(self.out, "\\{byte:02X}");
                }
            }
        }
        self.out.push('"');
    }
}

/// The numbers of an array, after the type they have.
fn numbers<T: std::fmt::Display>(held: &[T]) -> String {
    let mut out = String::new();
    for (index, number) in held.iter().enumerate() {
        let before = if index == 0 { ": " } else { ", " };
        let _ = write!(out, "{before}{number}");
    }
    out
}

/// A number `bits` wide, with the sign it has at that width.
fn signed(value: Number, bits: u32) -> String {
    if bits == 1 {
        return (!value.is_zero()).to_string();
    }
    let below_zero = bits > 0 && value.bit(bits as usize - 1);
    let size = if below_zero {
        value.wrapping_neg() & low_ones(bits)
    } else {
        value
    };
    let sign = if below_zero { "-" } else { "" };
    format!("{sign}{size} : i{bits}")
}
