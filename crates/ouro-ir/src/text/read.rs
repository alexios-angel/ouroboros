//! A function read from its text.

use ouro_core::Opcode;
use rustc_hash::FxHashMap;

use super::STACK;
use crate::attribute::{Attr, Attributes, Name};
use crate::function::{BlockId, Function, NewOp, OpId, Operands, RegionId, TypeId, ValueId};
use crate::kinds::{Does, Kind, Open};
use crate::number::{Number, WIDEST, low_ones};
use crate::place::Place;
use crate::wire;

/// Why a text is no function.
#[derive(Clone, Debug, PartialEq, Eq, thiserror::Error)]
#[error("line {line}: {what}")]
pub(crate) struct Unreadable {
    /// The line it was found on, from one.
    pub line: usize,
    /// What is wrong there.
    pub what: String,
}

type Read<T> = Result<T, Unreadable>;

/// How deep regions and lists may stand in one another. A text may come from
/// anywhere, and each level takes some of the stack.
const DEEPEST: u32 = 200;

/// Read a function. `spaces` are the names of the address spaces, by their
/// numbers.
pub(crate) fn read(text: &str, spaces: &[Name]) -> Read<Function> {
    let mut reader = Reader {
        text,
        at: 0,
        spaces,
        function: Function::new(Vec::new()),
        values: FxHashMap::default(),
        defined: Vec::new(),
        blocks: FxHashMap::default(),
        unknown: Vec::new(),
        depth: 0,
    };
    reader.function()?;
    if let Some(late) = reader.unknown.first() {
        let what = format!("%{} is not defined", late.operand.name);
        return Err(reader.unreadable_at(late.operand.at, what));
    }
    let ops = 0..reader.function.ops.len();
    for op in ops.map(OpId::new) {
        if !reader.function.hands_what_is_taken(op) {
            return Err(reader.unreadable("a branch hands on other than its blocks take"));
        }
    }
    Ok(reader.function)
}

/// The first of the values a name stands for, and how many there are.
type Named = (ValueId, u32);

/// An operand that was read before the value it names.
struct Unknown<'a> {
    op: OpId,
    index: usize,
    operand: Operand<'a>,
    ty: TypeId,
}

/// An operand as it is written: `%name`, or `%name#1` for one of several
/// results.
#[derive(Clone, Copy)]
struct Operand<'a> {
    name: &'a str,
    part: u32,
    at: usize,
}

/// What the text of one operation says.
#[derive(Default)]
struct Written<'a> {
    name: String,
    operands: Vec<Operand<'a>>,
    operand_types: Vec<TypeId>,
    successors: Vec<BlockId>,
    held: Attributes,
    regions: Vec<RegionId>,
    result_types: Vec<TypeId>,
}

struct Reader<'a> {
    text: &'a str,
    /// How much of the text is read.
    at: usize,
    spaces: &'a [Name],
    function: Function,
    /// The values that can be named here.
    values: FxHashMap<&'a str, Named>,
    /// Their names, in the order they were met.
    defined: Vec<&'a str>,
    /// The blocks of the region that is read, and whether each was met yet,
    /// rather than only led to.
    blocks: FxHashMap<&'a str, (BlockId, bool)>,
    unknown: Vec<Unknown<'a>>,
    depth: u32,
}

/// The text itself: what comes next in it.
impl<'a> Reader<'a> {
    fn unreadable(&self, what: impl Into<String>) -> Unreadable {
        self.unreadable_at(self.at, what)
    }

    fn unreadable_at(&self, at: usize, what: impl Into<String>) -> Unreadable {
        Unreadable {
            line: 1 + self.text[..at].matches('\n').count(),
            what: what.into(),
        }
    }

    fn left(&self) -> &'a str {
        &self.text[self.at..]
    }

    /// Go past blanks and comments.
    fn skip(&mut self) {
        loop {
            let left = self.left();
            let trimmed = left.trim_start();
            self.at += left.len() - trimmed.len();
            if !trimmed.starts_with("//") {
                return;
            }
            self.at += trimmed.find('\n').unwrap_or(trimmed.len());
        }
    }

    fn sees(&mut self, what: &str) -> bool {
        self.skip();
        self.left().starts_with(what)
    }

    fn takes(&mut self, what: &str) -> bool {
        let seen = self.sees(what);
        if seen {
            self.at += what.len();
        }
        seen
    }

    fn expect(&mut self, what: &str) -> Read<()> {
        if self.takes(what) {
            return Ok(());
        }
        let found: String = self.left().chars().take(20).collect();
        Err(self.unreadable(format!("`{what}` expected, not `{found}`")))
    }

    /// What is left up to the first character that isn't one of these.
    fn while_in(&mut self, is_in: impl Fn(char) -> bool) -> &'a str {
        let left = self.left();
        let stop = left.find(|found| !is_in(found)).unwrap_or(left.len());
        self.at += stop;
        &left[..stop]
    }

    /// A name: letters, digits, `_`, `$` and `.`. It follows at once.
    fn name(&mut self) -> Read<&'a str> {
        let name = self.while_in(|found| found.is_ascii_alphanumeric() || "_$.".contains(found));
        if name.is_empty() {
            return Err(self.unreadable("a name expected"));
        }
        Ok(name)
    }

    /// A text in quotes.
    fn quoted(&mut self) -> Read<String> {
        self.expect("\"")?;
        let mut bytes = Vec::new();
        loop {
            let next = self.left().bytes().next();
            self.at += usize::from(next.is_some());
            match next {
                Some(b'"') => break,
                Some(b'\\') => bytes.push(self.escaped()?),
                Some(plain) => bytes.push(plain),
                None => return Err(self.unreadable("a text without an end")),
            }
        }
        String::from_utf8(bytes).map_err(|_| self.unreadable("a text that is no UTF-8"))
    }

    /// The byte that what follows a backslash stands for.
    fn escaped(&mut self) -> Read<u8> {
        let mut left = self.left().bytes();
        let (first, second) = (left.next(), left.next());
        let digit = |byte: Option<u8>| char::from(byte?).to_digit(16);
        let (byte, length) = match (first, digit(first), digit(second)) {
            (Some(b'n'), ..) => (b'\n', 1),
            (Some(b't'), ..) => (b'\t', 1),
            (Some(plain @ (b'\\' | b'"')), ..) => (plain, 1),
            (_, Some(high), Some(low)) => ((high * 16 + low) as u8, 2),
            _ => return Err(self.unreadable("an escape that is none")),
        };
        self.at += length;
        Ok(byte)
    }

    /// Items between `open` and `close`, with commas between them.
    fn listed(
        &mut self,
        open: &str,
        close: &str,
        mut item: impl FnMut(&mut Self) -> Read<()>,
    ) -> Read<()> {
        self.expect(open)?;
        if self.takes(close) {
            return Ok(());
        }
        loop {
            item(self)?;
            if !self.takes(",") {
                return self.expect(close);
            }
        }
    }

    /// Go one level deeper for as long as `inner` takes.
    fn deeper<T>(&mut self, inner: impl FnOnce(&mut Self) -> Read<T>) -> Read<T> {
        if self.depth == DEEPEST {
            return Err(self.unreadable("it is nested too deeply"));
        }
        self.depth += 1;
        let found = inner(self);
        self.depth -= 1;
        found
    }
}

/// What an operation carries.
impl Reader<'_> {
    /// A whole number, whether it is below zero, and how it is written.
    fn digits(&mut self) -> Read<(bool, Number)> {
        self.skip();
        let below_zero = self.takes("-");
        let digits = self.while_in(|found| found.is_ascii_digit());
        let size = Number::from_str_radix(digits, 10).ok();
        match size.filter(|_| !digits.is_empty()) {
            Some(size) => Ok((below_zero, size)),
            None => Err(self.unreadable("a number expected, of at most 512 bits")),
        }
    }

    /// A number as wide as a machine word, with a sign or without one: as it
    /// is, or as xDSL writes one that has no type.
    fn word(&mut self) -> Read<Attr> {
        let wrapped = self.takes("#builtin.int<");
        let (below_zero, size) = self.digits()?;
        if wrapped {
            self.expect(">")?;
        }
        self.whole(below_zero, size)
    }

    /// A number that is an `i64`, or an address when it is too large for one.
    fn whole(&self, below_zero: bool, size: Number) -> Read<Attr> {
        let size = u64::try_from(size).ok();
        let held = match (below_zero, size) {
            (true, Some(size)) => 0_i64.checked_sub_unsigned(size).map(Attr::Int),
            (false, Some(size)) => Some(i64::try_from(size).map_or(Attr::Address(size), Attr::Int)),
            (_, None) => None,
        };
        held.ok_or_else(|| self.unreadable("a number of more than 64 bits"))
    }

    fn offset(&mut self) -> Read<(i64, u64)> {
        match self.word()? {
            Attr::Int(held) => Ok((held, held as u64)),
            Attr::Address(held) => Ok((held as i64, held)),
            _ => Err(self.unreadable("an offset expected")),
        }
    }

    /// A number, and the type after it.
    fn number(&mut self) -> Read<Attr> {
        let (below_zero, size) = self.digits()?;
        if !self.takes(":") {
            return self.whole(below_zero, size);
        }
        self.skip();
        let ty = self.name()?;
        if ty == "ui64" || ty == "i64" {
            let held = self.whole(below_zero, size)?;
            return Ok(match held {
                // An `i64` has no sign of its own, so either spelling is one.
                Attr::Address(held) if ty == "i64" => Attr::Int(held as i64),
                Attr::Int(held) if ty == "ui64" && held >= 0 => Attr::Address(held as u64),
                held => held,
            });
        }
        let bits = self.width(ty)?;
        let value = if below_zero {
            size.wrapping_neg() & low_ones(bits)
        } else {
            size
        };
        if value > low_ones(bits) {
            return Err(self.unreadable(format!("a number that is no {ty}")));
        }
        let bits = Some(bits);
        Ok(Attr::Number { value, bits })
    }

    fn width(&self, ty: &str) -> Read<u32> {
        let bits = ty.strip_prefix('i').and_then(|bits| bits.parse().ok());
        bits.filter(|bits| (1..=WIDEST).contains(bits))
            .ok_or_else(|| self.unreadable(format!("`{ty}` is no type of a number")))
    }

    fn place(&mut self) -> Read<Attr> {
        let name = self.quoted()?;
        self.expect(",")?;
        let (signed, offset) = self.offset()?;
        self.expect(",")?;
        let (_, size) = self.offset()?;
        self.expect(">")?;
        let size = u32::try_from(size).map_err(|_| self.unreadable("a place too large"))?;
        if name == STACK {
            return Ok(Attr::Place(Place::stack(signed, size)));
        }
        let space = self.spaces.iter().position(|held| **held == *name);
        let Some(space) = space else {
            return Err(self.unreadable(format!("there is no space \"{name}\"")));
        };
        let space = space as u32;
        Ok(Attr::Place(Place {
            space,
            offset,
            size,
        }))
    }

    /// The numbers of an array, after the name of their type.
    fn array<T: TryFrom<i64>>(&mut self) -> Read<Vec<T>> {
        let mut held = Vec::new();
        if self.takes(">") {
            return Ok(held);
        }
        self.listed(":", ">", |reader| {
            let (number, _) = reader.offset()?;
            let number = T::try_from(number);
            held.push(number.map_err(|_| reader.unreadable("a number too large for its array"))?);
            Ok(())
        })?;
        Ok(held)
    }

    fn attr(&mut self) -> Read<Attr> {
        self.skip();
        let start = self.at;
        for (word, value) in [("true", Number::ONE), ("false", Number::ZERO)] {
            if self.takes(word) {
                let bits = Some(1);
                return Ok(Attr::Number { value, bits });
            }
        }
        let first = self.left().chars().next().unwrap_or_default();
        if first == '"' {
            return Ok(Attr::Text(self.quoted()?.into()));
        }
        if first == '[' {
            return self.deeper(Self::list);
        }
        if self.takes("#pcode.varnode<") {
            return self.place();
        }
        if self.takes("array<i32") {
            return Ok(Attr::Counts(self.array()?));
        }
        if self.takes("array<i64") {
            return Ok(Attr::Ints(self.array()?));
        }
        if self.sees("#builtin.int<") {
            return self.word();
        }
        if (first == '-' || first.is_ascii_digit()) && self.is_whole() {
            return self.number();
        }
        self.at = start;
        self.anything_else()
    }

    /// Whether the number that comes next is a whole one.
    fn is_whole(&self) -> bool {
        let digits = self.left().trim_start_matches(['-']);
        let after = digits.trim_start_matches(|digit: char| digit.is_ascii_digit());
        !after.starts_with(['.', 'e', 'x'])
    }

    fn list(&mut self) -> Read<Attr> {
        let mut held = Vec::new();
        self.listed("[", "]", |reader| {
            held.push(reader.attr()?);
            Ok(())
        })?;
        Ok(Attr::List(held))
    }

    /// An attribute this crate has no form for: its text, up to the comma or
    /// the bracket that ends it.
    fn anything_else(&mut self) -> Read<Attr> {
        let start = self.at;
        let mut open = 0_u32;
        loop {
            let left = self.left();
            match left.chars().next() {
                Some('"') => {
                    self.quoted()?;
                    continue;
                }
                Some('-') if left.starts_with("->") => self.at += 1,
                Some('<' | '(' | '[' | '{') => open += 1,
                Some(',' | '>' | ')' | ']' | '}') if open == 0 => break,
                Some('>' | ')' | ']' | '}') => open -= 1,
                Some(_) => {}
                None => return Err(self.unreadable("an attribute without an end")),
            }
            self.at += left.chars().next().map_or(0, char::len_utf8);
        }
        let held = self.text[start..self.at].trim();
        if held.is_empty() {
            return Err(self.unreadable("an attribute expected"));
        }
        Ok(Attr::Other(held.into()))
    }

    /// The attributes between two brackets, added to `held`.
    fn dictionary(&mut self, open: &str, close: &str, held: &mut Attributes) -> Read<()> {
        self.listed(open, close, |reader| {
            let name = if reader.sees("\"") {
                reader.quoted()?.into()
            } else {
                Name::from(reader.name()?)
            };
            let attr = if reader.takes("=") {
                reader.attr()?
            } else {
                Attr::Unit
            };
            if held.iter().any(|(before, _)| *before == name) {
                return Err(reader.unreadable(format!("`{name}` is there twice")));
            }
            held.push((name, attr));
            Ok(())
        })
    }
}

/// Operations, blocks and regions.
impl<'a> Reader<'a> {
    fn function(&mut self) -> Read<()> {
        if self.takes("func.func") {
            self.expect("@")?;
            self.name()?;
            self.expect("(")?;
            self.expect(")")?;
            return self.region(RegionId::TOP).and_then(|()| self.end());
        }
        self.expect("\"func.func\"")?;
        self.expect("(")?;
        self.expect(")")?;
        let mut held = Attributes::new();
        self.dictionary("<{", "}>", &mut held)?;
        self.expect("(")?;
        self.region(RegionId::TOP)?;
        self.expect(")")?;
        if self.sees("{") {
            self.dictionary("{", "}", &mut held)?;
        }
        for part in [":", "(", ")", "->", "(", ")"] {
            self.expect(part)?;
        }
        self.end()
    }

    fn end(&mut self) -> Read<()> {
        self.skip();
        if self.left().is_empty() {
            Ok(())
        } else {
            Err(self.unreadable("something is left after the function"))
        }
    }

    fn region(&mut self, region: RegionId) -> Read<()> {
        let outer = std::mem::take(&mut self.blocks);
        let seen = self.defined.len();
        self.deeper(|reader| reader.blocks_of(region))?;
        if let Some((name, _)) = self.blocks.iter().find(|(_, (_, met))| !met) {
            return Err(self.unreadable(format!("^{name} is not defined")));
        }
        // Nothing in a region is seen from outside it.
        self.link_the_late()?;
        self.blocks = outer;
        for name in self.defined.drain(seen..) {
            self.values.remove(name);
        }
        Ok(())
    }

    fn blocks_of(&mut self, region: RegionId) -> Read<()> {
        self.expect("{")?;
        if self.takes("}") {
            return Ok(());
        }
        let mut block = None;
        while !self.takes("}") {
            if self.takes("^") {
                block = Some(self.label(region)?);
                continue;
            }
            // The first block may go without a label.
            let block = *block.get_or_insert_with(|| {
                let first = self.function.new_block();
                self.function.add_block(region, first);
                first
            });
            self.op(block)?;
        }
        Ok(())
    }

    fn label(&mut self, region: RegionId) -> Read<BlockId> {
        let name = self.name()?;
        let block = self.block_named(name);
        if self.blocks.insert(name, (block, true)) == Some((block, true)) {
            return Err(self.unreadable(format!("^{name} is there twice")));
        }
        self.function.add_block(region, block);
        if self.sees("(") {
            self.listed("(", ")", |reader| {
                reader.expect("%")?;
                let name = reader.name()?;
                reader.expect(":")?;
                let ty = reader.ty()?;
                let argument = reader.function.add_arg(block, ty);
                reader.define(name, (argument, 1))
            })?;
        }
        self.expect(":")?;
        Ok(block)
    }

    /// The block of a name, which may not have been met yet.
    fn block_named(&mut self, name: &'a str) -> BlockId {
        let function = &mut self.function;
        let made = || (function.new_block(), false);
        self.blocks.entry(name).or_insert_with(made).0
    }

    fn define(&mut self, name: &'a str, named: Named) -> Read<()> {
        self.defined.push(name);
        match self.values.insert(name, named) {
            Some(_) => Err(self.unreadable(format!("%{name} is there twice"))),
            None => Ok(()),
        }
    }

    fn ty(&mut self) -> Read<TypeId> {
        self.skip();
        let name = self.name()?;
        if name == "index" {
            return Ok(self.function.index_type());
        }
        let bits = self.width(name)?;
        Ok(self.function.type_of_width(bits as i32))
    }

    fn types(&mut self, held: &mut Vec<TypeId>) -> Read<()> {
        self.listed("(", ")", |reader| {
            held.push(reader.ty()?);
            Ok(())
        })
    }

    fn operand(&mut self) -> Read<Operand<'a>> {
        self.expect("%")?;
        let at = self.at;
        let name = self.name()?;
        let part = if self.left().starts_with('#') {
            self.at += 1;
            self.while_in(|found| found.is_ascii_digit()).parse()
        } else {
            Ok(0)
        };
        let part = part.map_err(|_| self.unreadable("which of several results expected"))?;
        Ok(Operand { name, part, at })
    }

    /// The names of an operation's results, each with how many it stands for.
    fn result_names(&mut self) -> Read<Vec<(&'a str, u32)>> {
        let mut names = Vec::new();
        while self.takes("%") {
            let name = self.name()?;
            let count = if self.takes(":") {
                self.skip();
                self.while_in(|found| found.is_ascii_digit()).parse()
            } else {
                Ok(1)
            };
            names.push((name, count.unwrap_or(0)));
            if !self.takes(",") {
                self.expect("=")?;
                break;
            }
        }
        Ok(names)
    }

    fn op(&mut self, block: BlockId) -> Read<()> {
        self.skip();
        let start = self.at;
        let names = self.result_names()?;
        let mut written = if self.sees("\"") {
            self.generic()?
        } else {
            self.short()?
        };
        let count: u32 = names.iter().map(|(_, count)| count).sum();
        if count as usize != written.result_types.len() {
            let name = &written.name;
            return Err(self.unreadable(format!("`{name}` makes another number of values")));
        }
        let at = self.address(&mut written.held)?;
        let kind = self.kind(&mut written)?;
        let op = self.make(start, kind, at, &written)?;
        self.function.add_last(block, op);
        let mut first = self.function[op].first_result;
        for (name, count) in names {
            self.define(name, (first, count))?;
            first = ValueId(first.0 + count);
        }
        Ok(())
    }

    fn generic(&mut self) -> Read<Written<'a>> {
        let mut written = Written {
            name: self.quoted()?,
            ..Written::default()
        };
        self.listed("(", ")", |reader| {
            written.operands.push(reader.operand()?);
            Ok(())
        })?;
        if self.sees("[") {
            self.listed("[", "]", |reader| {
                reader.expect("^")?;
                let name = reader.name()?;
                written.successors.push(reader.block_named(name));
                Ok(())
            })?;
        }
        if self.sees("<{") {
            self.dictionary("<{", "}>", &mut written.held)?;
        }
        if self.sees("(") {
            self.listed("(", ")", |reader| {
                let region = reader.function.new_region();
                written.regions.push(region);
                reader.region(region)
            })?;
        }
        if self.sees("{") {
            self.dictionary("{", "}", &mut written.held)?;
        }
        self.expect(":")?;
        self.types(&mut written.operand_types)?;
        self.expect("->")?;
        if self.sees("(") {
            self.types(&mut written.result_types)?;
        } else {
            written.result_types.push(self.ty()?);
        }
        Ok(written)
    }

    /// A branch in its own short form.
    fn short(&mut self) -> Read<Written<'a>> {
        let mut written = Written {
            name: self.name()?.to_owned(),
            ..Written::default()
        };
        match written.name.as_str() {
            "cf.br" => {
                self.target(&mut written)?;
            }
            "cf.cond_br" => {
                written.operands.push(self.operand()?);
                written.operand_types.push(self.function.type_of_width(1));
                self.expect(",")?;
                let then = self.target(&mut written)?;
                self.expect(",")?;
                let other = self.target(&mut written)?;
                let handed = Attr::Counts(vec![1, then, other]);
                written.held.push(("operandSegmentSizes".into(), handed));
            }
            name => {
                return Err(self.unreadable(format!("`{name}` has no short form here")));
            }
        }
        Ok(written)
    }

    /// Where a branch leads, and how many values it hands on.
    fn target(&mut self, written: &mut Written<'a>) -> Read<u32> {
        self.expect("^")?;
        let name = self.name()?;
        written.successors.push(self.block_named(name));
        if !self.takes("(") {
            return Ok(0);
        }
        let before = written.operands.len();
        self.listed("", ":", |reader| {
            written.operands.push(reader.operand()?);
            Ok(())
        })?;
        self.listed("", ")", |reader| {
            written.operand_types.push(reader.ty()?);
            Ok(())
        })?;
        Ok((written.operands.len() - before) as u32)
    }

    /// Take the address of the instruction out of what an operation has.
    fn address(&self, held: &mut Attributes) -> Read<Option<u64>> {
        let Some(found) = held.iter().position(|(name, _)| &**name == "at") else {
            return Ok(None);
        };
        match held.remove(found).1 {
            Attr::Address(at) => Ok(Some(at)),
            Attr::Int(at) if at >= 0 => Ok(Some(at as u64)),
            _ => Err(self.unreadable("`at` is no address")),
        }
    }

    fn kind(&self, written: &mut Written<'a>) -> Read<Kind> {
        let name = &written.name;
        let kind = match Kind::read(name, &mut written.held) {
            Some(Ok(kind)) => kind,
            Some(Err(property)) => {
                let what = format!("`{property}` of `{name}` is missing, or is something else");
                return Err(self.unreadable(what));
            }
            None => match computation(name) {
                Some(opcode) => opcode.into(),
                None => return Ok(open(written)),
            },
        };
        if let Some((left, _)) = written.held.first() {
            return Err(self.unreadable(format!("`{name}` has no `{left}`")));
        }
        Ok(kind)
    }

    /// Make the operation. What it reads that was not met yet is linked at
    /// the end of the region.
    fn make(
        &mut self,
        start: usize,
        kind: Kind,
        at: Option<u64>,
        written: &Written<'a>,
    ) -> Read<OpId> {
        if written.operands.len() != written.operand_types.len() {
            let name = &written.name;
            return Err(self.unreadable(format!("`{name}` reads another number of values")));
        }
        let named = |operand: &Operand<'_>| self.known(operand).unwrap_or(ValueId::ERASED);
        let operands: Operands = written.operands.iter().map(named).collect();
        let new = NewOp::reading(kind, &operands)
            .making(&written.result_types)
            .leading_to(&written.successors)
            .holding(&written.regions)
            .from(at);
        if wire::check_shape(&self.function, &new).is_err() {
            let what = format!("`{}` has another shape than its class", written.name);
            return Err(self.unreadable_at(start, what));
        }
        let op = self.function.create(new);
        for (index, operand) in written.operands.iter().enumerate() {
            let (operand, ty) = (*operand, written.operand_types[index]);
            let read = Unknown {
                op,
                index,
                operand,
                ty,
            };
            if operands[index] == ValueId::ERASED {
                self.unknown.push(read);
            } else {
                self.check_type(operands[index], &read)?;
            }
        }
        Ok(op)
    }

    fn known(&self, operand: &Operand<'_>) -> Option<ValueId> {
        let (first, count) = self.values.get(operand.name)?;
        (operand.part < *count).then(|| ValueId(first.0 + operand.part))
    }

    fn check_type(&self, value: ValueId, read: &Unknown<'_>) -> Read<()> {
        if self.function[value].ty == read.ty {
            return Ok(());
        }
        let what = format!("%{} is of another type", read.operand.name);
        Err(self.unreadable_at(read.operand.at, what))
    }

    /// Link what was read before it was met, as far as it is met now.
    fn link_the_late(&mut self) -> Read<()> {
        for late in std::mem::take(&mut self.unknown) {
            let Some(value) = self.known(&late.operand) else {
                self.unknown.push(late);
                continue;
            };
            self.check_type(value, &late)?;
            self.function.set_operand(late.op, late.index, value);
        }
        Ok(())
    }
}

/// The computation of a name: `pcode.int_add`.
fn computation(name: &str) -> Option<Opcode> {
    let name = name.strip_prefix("pcode.")?;
    let mut computations = Opcode::ALL.iter().filter(|opcode| opcode.is_computation());
    computations
        .find(|opcode| opcode.name().to_lowercase() == name)
        .copied()
}

/// An operation no table has: it may do anything, unless it says otherwise.
fn open(written: &mut Written<'_>) -> Kind {
    let mut attributes = std::mem::take(&mut written.held);
    let says = [Does::Computes, Does::Ends].into_iter().find_map(|does| {
        let word = (Name::from("does"), Attr::Text(does.name().into()));
        let at = attributes.iter().position(|held| *held == word)?;
        attributes.remove(at);
        Some(does)
    });
    // One that leads somewhere can only end its block.
    let leads = !written.successors.is_empty();
    let does = says.unwrap_or(if leads { Does::Ends } else { Does::Acts });
    let name = written.name.as_str().into();
    Kind::Open(Box::new(Open {
        name,
        attributes,
        does,
    }))
}
