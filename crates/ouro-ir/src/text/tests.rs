//! Text read and written, for functions written out here and made up ones.

use ouro_core::Opcode;
use proptest::prelude::*;

use super::{read, write};
use crate::attribute::{Attr, Attributes, Name};
use crate::function::{BlockId, Function, NewOp, OpId, RegionId, TypeId, ValueId};
use crate::kinds::{Cf, Does, Kind, Open, Pcode, Scf};
use crate::place::Place;
use crate::testing::spaces;
use ouro_core::number::{Number, low_ones};

/// A function with every form there is, as `mlir-opt` 23 prints it, but for
/// the comments after the labels.
const SAMPLE: &str = r#""func.func"() <{function_type = () -> (), sym_name = "f"}> ({
  %0 = "pcode.input"() <{varnode = #pcode.varnode<"register", 16, 4>}> {at = 4096 : ui64} : () -> i32
  %1 = "pcode.const"() <{value = -8 : i32}> : () -> i32
  %2 = "pcode.const"() <{value = true}> : () -> i1
  %3:2 = "pcode.call"(%0) <{inputs = [#pcode.varnode<"stack", -8, 4>], outputs = [], reals = array<i32: 1, 2>, returns_real, target = 18446744073709551615 : ui64}> : (i32) -> (i64, i32)
  "cf.cond_br"(%2, %0)[^bb1, ^bb2] <{operandSegmentSizes = array<i32: 1, 1, 0>}> : (i1, i32) -> ()
^bb1(%4: i32):
  %5:2 = "scf.if"(%2) ({
    "scf.yield"(%4, %4) : (i32, i32) -> ()
  }, {
    %8 = "pcode.int_add"(%4, %1) : (i32, i32) -> i32
    "scf.yield"(%8, %4) : (i32, i32) -> ()
  }) {at = 4100 : ui64} : (i1) -> (i32, i32)
  "cf.br"(%5#1)[^bb3] : (i32) -> ()
^bb2:
  "cf.br"(%1)[^bb3] : (i32) -> ()
^bb3(%6: i32):
  %7 = "high.symbol"() <{address = 0 : ui64, offset = -9223372036854775808 : i64, symbol = "a\22b\0A\\", text = "\C3\A9"}> : () -> i64
  "loop.once"(%6) <{big = -1 : i128, kind = #loop<on (a, "b>")>, step = 1.500000e+00 : f32}> ({
  ^bb0(%arg0: i32):
    "loop.end"(%arg0) {does = "ends"} : (i32) -> ()
  }) : (i32) -> ()
  "pcode.return"(%3#0) : (i64) -> ()
}) : () -> ()
"#;

fn read_here(text: &str) -> Function {
    read(text, &spaces()).unwrap_or_else(|why| panic!("{why}\n{text}"))
}

fn written(function: &Function) -> String {
    write(function, "f", &spaces())
}

#[test]
fn a_function_is_written_as_it_was_read() {
    assert_eq!(written(&read_here(SAMPLE)), SAMPLE);
}

#[test]
fn the_short_forms_and_what_xdsl_prints_are_read() {
    let short = r#"
        // Names may be words, and a number may have no type of its own.
        func.func @anything() {
          %rdi = "pcode.input"() <{"varnode" = #pcode.varnode<"register", #builtin.int<56>, #builtin.int<8>>}> {"at" = #builtin.int<4096>} : () -> i64
          %flag = "pcode.bool"(%rdi) : (i64) -> i1
          cf.br ^turn(%rdi : i64)
        ^turn(%n: i64):
          cf.cond_br %flag, ^turn(%late : i64), ^done
        ^done:
          %late = "pcode.const"() <{value = 18446744073709551615 : i64}> : () -> i64
          "pcode.return"(%n) : (i64) -> ()
        }"#;
    let whole = r#""func.func"() <{function_type = () -> (), sym_name = "f"}> ({
  %0 = "pcode.input"() <{varnode = #pcode.varnode<"register", 56, 8>}> {at = 4096 : ui64} : () -> i64
  %1 = "pcode.bool"(%0) : (i64) -> i1
  "cf.br"(%0)[^bb1] : (i64) -> ()
^bb1(%2: i64):
  "cf.cond_br"(%1, %3)[^bb1, ^bb2] <{operandSegmentSizes = array<i32: 1, 1, 0>}> : (i1, i64) -> ()
^bb2:
  %3 = "pcode.const"() <{value = -1 : i64}> : () -> i64
  "pcode.return"(%2) : (i64) -> ()
}) : () -> ()
"#;
    assert_eq!(written(&read_here(short)), whole);
}

#[test]
fn what_is_read_is_linked_to_its_readers() {
    let function = read_here(SAMPLE);
    let entry = function.entry().expect("there is a block");
    let input = function.ops_of(entry).next().expect("it has operations");
    let readers: Vec<_> = function
        .readers(function.result(input))
        .map(|read| function[read.op].kind.clone())
        .collect();
    // The newest first: the branch, and then the call before it.
    assert_eq!(readers[0], Cf::CondBranch { handed: [1, 0] });
    assert_eq!(readers.len(), 2);
    let last = function.blocks_in_order().last().expect("there are blocks");
    assert_eq!(function.branches_to(last).count(), 2);
}

/// Put `body` into a function, and say what is wrong with it and where.
fn refused(body: &str) -> String {
    let text = format!("func.func @f() {{\n{body}\n}}");
    match read(&text, &spaces()) {
        Ok(_) => panic!("it is read: {body}"),
        Err(why) => why.to_string(),
    }
}

/// The same, after a value `%v` of eight bits, on line 2.
fn refused_after(line: &str) -> String {
    refused(&format!("%v = \"pcode.undef\"() : () -> i8\n{line}"))
}

/// Check that each text is refused, and what is said of it.
fn all_refused(refused: fn(&str) -> String, texts: &[(&str, &str)]) {
    for (text, says) in texts {
        assert_eq!(refused(text), *says);
    }
}

#[test]
fn a_value_is_read_as_it_was_made() {
    let texts = [
        (
            r#""pcode.return"(%w) : (i8) -> ()"#,
            "line 3: %w is not defined",
        ),
        (
            r#""pcode.return"(%v) : (i9) -> ()"#,
            "line 3: %v is of another type",
        ),
        (
            r#""pcode.return"(%v#1) : (i8) -> ()"#,
            "line 3: %v is not defined",
        ),
        (
            r#"%v = "pcode.undef"() : () -> i8"#,
            "line 3: %v is there twice",
        ),
    ];
    all_refused(refused_after, &texts);
}

#[test]
fn an_operation_has_the_shape_of_its_class() {
    let texts = [
        (
            r#"%b = "pcode.bool"(%v) : () -> i1"#,
            "line 3: `pcode.bool` reads another number of values",
        ),
        (
            r#"%a, %b = "pcode.bool"(%v) : (i8) -> i1"#,
            "line 3: `pcode.bool` makes another number of values",
        ),
        (
            r#""pcode.bool"(%v, %v) : (i8, i8) -> ()"#,
            "line 3: `pcode.bool` has another shape than its class",
        ),
        ("cf.br ^on", "line 3: ^on is not defined"),
        (
            "cf.br ^on(%v : i8)\n^on:",
            "line 3: a branch hands on other than its blocks take",
        ),
        (
            "func.return",
            "line 3: `func.return` has no short form here",
        ),
    ];
    all_refused(refused_after, &texts);
}

#[test]
fn an_operation_carries_what_its_table_says() {
    let missing = "line 2: `value` of `pcode.const` is missing, or is something else";
    let texts = [
        (r#"%c = "pcode.const"() : () -> i8"#, missing),
        (
            r#"%c = "pcode.const"() <{value = 256 : i8}> : () -> i8"#,
            "line 2: a number that is no i8",
        ),
        (
            r#"%u = "pcode.undef"() <{x}> : () -> i8"#,
            "line 2: `pcode.undef` has no `x`",
        ),
        (
            r#""a.b"() <{x = 1, x = 2}> : () -> ()"#,
            "line 2: `x` is there twice",
        ),
        (
            r#""a.b"() {at = "x"} : () -> ()"#,
            "line 2: `at` is no address",
        ),
        (
            r#""a.b"() {at = -1} : () -> ()"#,
            "line 2: `at` is no address",
        ),
    ];
    all_refused(refused, &texts);
}

#[test]
fn a_text_or_a_number_that_is_none_is_refused() {
    let texts = [
        (
            r#""a.b"() <{x = "\G0"}> : () -> ()"#,
            "line 2: an escape that is none",
        ),
        (
            r#""a.b"() <{x = "abc}> : () -> ()"#,
            "line 2: a text without an end",
        ),
        (
            r#""a.b"() <{x = "\FF"}> : () -> ()"#,
            "line 2: a text that is no UTF-8",
        ),
        (
            r#""a.b"() <{x = 99999999999999999999}> : () -> ()"#,
            "line 2: a number of more than 64 bits",
        ),
        (
            r#""a.b"() <{x = -1 : ui64}> : () -> ()"#,
            "line 2: a number that is no ui64",
        ),
        (
            r#""a.b"() <{x = array<i32: 1, -1>}> : () -> ()"#,
            "line 2: a number too large for its array",
        ),
        (
            r#""a.b"() <{x = #pcode.varnode<"stack", 0, 4294967296>}> : () -> ()"#,
            "line 2: a place too large",
        ),
        (
            r#""a.b"() <{x = #pcode.varnode<"disk", 0, 1>}> : () -> ()"#,
            "line 2: there is no space \"disk\"",
        ),
    ];
    all_refused(refused, &texts);
}

#[test]
fn what_is_no_text_of_a_function_is_refused() {
    let texts = [
        (
            r#"%u = "pcode.undef"() : () -> !x"#,
            "line 2: found '!' expected '(', or a type",
        ),
        (
            r#"%u = "pcode.undef"() : () -> i513"#,
            "line 2: `i513` is no type of a number",
        ),
        ("^a:\n^a:", "line 3: ^a is there twice"),
        ("}\n{", "line 3: found '{' expected end of input"),
        (
            "= 5",
            "line 2: found '=' expected a value, an operation, a block, or '}'",
        ),
        (
            r#""a.b"(%v#x) : (i8) -> ()"#,
            "line 2: which of several results expected",
        ),
        (
            r#"%v:99999999999 = "a.b"() : () -> ()"#,
            "line 2: a name stands for too many results",
        ),
        (
            "\"a.b\"() ({",
            "line 3: found end of input expected ',', or ')'",
        ),
    ];
    all_refused(refused, &texts);
}

#[test]
fn a_text_has_one_function() {
    let texts = [
        (
            "",
            "line 1: found end of input expected 'func.func', or a function in the generic form",
        ),
        (
            r#""a.b"() ({}) : () -> ()"#,
            "line 1: a function expected, not `a.b`",
        ),
        (
            r#""func.func"() ({}, {}) : () -> ()"#,
            "line 1: a function expected, not `func.func`",
        ),
    ];
    for (text, says) in texts {
        let why = read(text, &spaces()).err().expect("it is no function");
        assert_eq!(why.to_string(), says);
    }
}

#[test]
fn an_attribute_without_a_form_of_its_own_is_kept_as_its_text() {
    let texts = [
        "affine_map<(d0) -> (d0, 1)>",
        "dense<[1, 2]> : tensor<2xi32>",
        "!p.t<4, \"a>\">",
        "0x1F : f32",
        "-1.5e-3",
    ];
    for text in texts {
        let body = format!("func.func @f() {{ \"a.b\"() <{{x = {text}, y}}> : () -> () }}");
        let function = read_here(&body);
        assert!(written(&function).contains(&format!("<{{x = {text}, y}}>")));
        let Kind::Open(held) = &function[OpId::new(0)].kind else {
            panic!("`a.b` is in no table");
        };
        assert_eq!(held.attributes[0].1, Attr::Other(text.into()));
    }
}

/// Only the Python knows what a type that is no plain integer is.
#[test]
fn a_type_that_is_no_integer_is_written_by_its_number() {
    let mut function = Function::new(vec![-1, 0]);
    let block = function.new_block();
    function.add_block(RegionId::TOP, block);
    function.add_arg(block, TypeId::new(0));
    function.add_arg(block, TypeId::new(1));
    let text = written(&function);
    assert!(
        text.contains("^bb0(%arg0: !python.type_0, %arg1: !python.type_1):"),
        "{text}"
    );
}

#[test]
fn what_is_nested_as_deeply_as_it_may_be_is_read() {
    let (open, close) = ("\"a.b\"() ({\n", "}) : () -> ()\n");
    let text = [open.repeat(199), close.repeat(199)].concat();
    let function = read_here(&format!("func.func @f() {{ {text} }}"));
    assert_eq!(kinds(&function, RegionId::TOP).len(), 199);
    let (open, close) = ("[".repeat(397), "]".repeat(397));
    let text = format!("\"a.b\"() <{{x = {open}{close}}}> : () -> ()");
    assert!(written(&read_here(&format!("func.func @f() {{ {text} }}"))).contains(&open));
}

#[test]
fn what_is_nested_too_deeply_is_refused_and_not_followed() {
    let deep = "[".repeat(100_000);
    assert_eq!(
        refused(&format!("\"a.b\"() <{{x = {deep}")),
        "line 2: it is nested too deeply"
    );
}

/// What a made up function is made of: numbers that a strategy chose.
struct Choices<'a>(std::slice::Iter<'a, u32>);

impl Choices<'_> {
    /// Any number, or 0 once no choice is left.
    fn any(&mut self) -> u32 {
        self.0.next().copied().unwrap_or(0)
    }

    fn below(&mut self, limit: usize) -> usize {
        self.any() as usize % limit
    }

    fn one_of<T: Clone>(&mut self, items: &[T]) -> T {
        items[self.below(items.len())].clone()
    }

    fn long(&mut self) -> u64 {
        u64::from(self.any()) << 32 | u64::from(self.any())
    }

    fn some<T>(&mut self, mut item: impl FnMut(&mut Self) -> T) -> Vec<T> {
        (0..self.below(4)).map(|_| item(self)).collect()
    }

    fn place(&mut self) -> Place {
        let (space, offset, size) = (self.below(5) as u32, self.long(), self.any());
        if space == 4 {
            return Place::stack(offset as i64, size);
        }
        Place {
            space,
            offset,
            size,
        }
    }

    fn text(&mut self) -> Name {
        let letters = ["a", "\"", "\\", "\n", "\0", "é", "}", ">", "7F", "%", "//"];
        self.some(|choices| choices.one_of(&letters))
            .concat()
            .into()
    }

    /// What a property holds, by the word its table has for it.
    fn attr(&mut self, holds: &str, bits: u32) -> Attr {
        match holds {
            "flag" => Attr::Unit,
            "int" => Attr::Int(self.long() as i64),
            "address" => Attr::Address(self.long()),
            "text" => Attr::Text(self.text()),
            "place" => Attr::Place(self.place()),
            "places" => Attr::List(self.some(|choices| Attr::Place(choices.place()))),
            "counts" => Attr::Counts(self.some(|choices| choices.any() >> 1)),
            "ints" | "addresses" => Attr::Ints(self.some(|choices| choices.long() as i64)),
            "number" => {
                let limbs = std::array::from_fn(|_| self.long());
                let value = Number::from_limbs(limbs) & low_ones(bits);
                Attr::Number { value, bits: None }
            }
            holds => panic!("no property that holds {holds} is made here yet"),
        }
    }
}

/// Makes up functions, a region at a time.
struct Maker<'a> {
    choices: Choices<'a>,
    function: Function,
    types: Vec<TypeId>,
    /// The values that may be read here.
    seen: Vec<ValueId>,
}

const WIDTHS: [i32; 7] = [1, 8, 32, 64, 80, 128, 512];

impl Maker<'_> {
    fn function(numbers: &[u32]) -> Function {
        let function = Function::new(WIDTHS.to_vec());
        let mut maker = Maker {
            choices: Choices(numbers.iter()),
            types: (0..WIDTHS.len()).map(TypeId::new).collect(),
            function,
            seen: Vec::new(),
        };
        maker.types.push(maker.function.index_type());
        maker.region(RegionId::TOP, 0);
        maker.read_some_late();
        maker.function
    }

    fn region(&mut self, region: RegionId, depth: usize) {
        let before = self.seen.len();
        let blocks: Vec<_> = (0..=self.choices.below(3))
            .map(|_| self.block(region))
            .collect();
        for block in &blocks {
            for _ in 0..self.choices.below(6) {
                self.op(*block, depth);
            }
            self.end(*block, &blocks);
        }
        self.seen.truncate(before);
    }

    fn block(&mut self, region: RegionId) -> BlockId {
        let block = self.function.new_block();
        self.function.add_block(region, block);
        for _ in 0..self.choices.below(3) {
            let ty = self.choices.one_of(&self.types);
            let argument = self.function.add_arg(block, ty);
            self.seen.push(argument);
        }
        block
    }

    fn at(&mut self) -> Option<u64> {
        (self.choices.below(2) == 1).then(|| self.choices.long())
    }

    fn append(&mut self, block: BlockId, new: NewOp<'_>) -> OpId {
        let new = new.from(self.at());
        let op = self.function.create(new);
        self.function.add_last(block, op);
        let made: Vec<_> = self.function.results(op).collect();
        self.seen.extend(made);
        op
    }

    /// Any operation that doesn't end its block.
    fn op(&mut self, block: BlockId, depth: usize) {
        let read: Vec<_> = if self.seen.is_empty() {
            Vec::new()
        } else {
            let seen = self.seen.clone();
            self.choices.some(|choices| choices.one_of(&seen))
        };
        let types = self.types.clone();
        let made = self.choices.some(|choices| choices.one_of(&types));
        match self.choices.below(8) {
            0 if depth < 3 => self.holder(block, &read, depth),
            1 => {
                let kind = self.unknown(Does::Computes);
                self.append(block, NewOp::reading(kind, &read).making(&made));
            }
            2 => {
                let computations: Vec<_> = Opcode::ALL
                    .iter()
                    .filter(|op| op.is_computation())
                    .collect();
                let opcode = *self.choices.one_of(&computations);
                self.append(block, NewOp::reading(opcode, &read).making(&types[..1]));
            }
            _ => self.known(block),
        }
    }

    /// An operation that holds regions.
    fn holder(&mut self, block: BlockId, read: &[ValueId], depth: usize) {
        let regions: Vec<_> = (0..=self.choices.below(2))
            .map(|_| {
                let region = self.function.new_region();
                self.region(region, depth + 1);
                region
            })
            .collect();
        let kind = self.unknown(Does::Acts);
        self.append(block, NewOp::reading(kind, read).holding(&regions));
    }

    fn unknown(&mut self, does: Does) -> Kind {
        let words = [
            "flag", "int", "address", "text", "place", "places", "counts", "ints",
        ];
        let mut attributes: Attributes = Vec::new();
        for name in ["a", "b.c", "z_1"] {
            if self.choices.below(2) == 1 {
                let holds = self.choices.one_of(&words);
                attributes.push((name.into(), self.choices.attr(holds, 64)));
            }
        }
        let wide = Attr::Number {
            value: Number::from(self.choices.any()),
            bits: Some(33),
        };
        attributes.push(("wide".into(), wide));
        attributes.push(("other".into(), Attr::Other("#a.b<c, (d) -> e>".into())));
        attributes.sort_by(|one, other| one.0.cmp(&other.0));
        let name = "made.up".into();
        Kind::Open(Box::new(Open {
            name,
            attributes,
            does,
        }))
    }

    /// An operation a table has, with as many values as its entry says and
    /// with whatever its properties may hold.
    fn known(&mut self, block: BlockId) {
        let entries: Vec<_> = Kind::described()
            .filter(|entry| entry.does != Does::Ends)
            .collect();
        let entry = self.choices.one_of(&entries);
        let types = self.types.clone();
        let made: Vec<_> = entry
            .results
            .iter()
            .map(|_| self.choices.one_of(&types[..WIDTHS.len()]))
            .collect();
        let bits = made.first().map_or(64, |ty| WIDTHS[ty.index()] as u32);
        let mut held = Attributes::new();
        for property in entry.properties {
            if !property.optional || self.choices.below(2) == 1 {
                held.push((
                    property.name.into(),
                    self.choices.attr(property.holds, bits),
                ));
            }
        }
        let read: Vec<_> = entry.operands.iter().map(|_| self.value(block)).collect();
        let kind = Kind::read(entry.name, &mut held)
            .expect("it is in the table")
            .expect("all is there");
        self.append(block, NewOp::reading(kind, &read).making(&made));
    }

    fn value(&mut self, block: BlockId) -> ValueId {
        let seen = self.seen.clone();
        if seen.is_empty() {
            let ty = self.choices.one_of(&self.types);
            return self.made(block, ty);
        }
        self.choices.one_of(&seen)
    }

    fn made(&mut self, block: BlockId, ty: TypeId) -> ValueId {
        let op = self.append(block, NewOp::reading(Pcode::Undef, &[]).making(&[ty]));
        self.function.result(op)
    }

    /// End a block with a branch to some of `blocks`, or without one.
    fn end(&mut self, block: BlockId, blocks: &[BlockId]) {
        let [then, other] = [(); 2].map(|()| self.choices.one_of(blocks));
        match self.choices.below(4) {
            0 => {
                let handed = self.handed(block, then);
                self.append(
                    block,
                    NewOp::reading(Cf::Branch, &handed).leading_to(&[then]),
                );
            }
            1 => {
                let mut read = vec![self.made(block, TypeId::new(0))];
                read.extend(self.handed(block, then));
                read.extend(self.handed(block, other));
                let handed = [then, other].map(|to| self.function[to].args.len() as u32);
                let kind = Cf::CondBranch { handed };
                self.append(
                    block,
                    NewOp::reading(kind, &read).leading_to(&[then, other]),
                );
            }
            2 => {
                let kind = self.unknown(Does::Ends);
                self.append(block, NewOp::reading(kind, &[]).leading_to(blocks));
            }
            _ => {
                let read = [self.value(block)];
                self.append(block, NewOp::reading(Scf::Yield, &read));
            }
        }
    }

    /// A value for each argument of a block.
    fn handed(&mut self, block: BlockId, to: BlockId) -> Vec<ValueId> {
        let types: Vec<_> = self.function[to]
            .args
            .iter()
            .map(|arg| self.function[*arg].ty)
            .collect();
        types.into_iter().map(|ty| self.made(block, ty)).collect()
    }

    /// Let some operations read a value that is made further on.
    fn read_some_late(&mut self) {
        let blocks: Vec<_> = self.function.blocks_in_order().collect();
        let ops: Vec<_> = blocks
            .iter()
            .flat_map(|block| self.function.ops_of(*block))
            .collect();
        let made: Vec<_> = ops
            .iter()
            .flat_map(|op| self.function.results(*op))
            .collect();
        for op in ops {
            let count = self.function[op].operands.len();
            if count > 0 && !made.is_empty() && self.choices.below(3) == 0 {
                let (index, value) = (self.choices.below(count), self.choices.one_of(&made));
                self.function.set_operand(op, index, value);
            }
        }
    }
}

/// What each operation is, in the order they are written in.
fn kinds(function: &Function, region: RegionId) -> Vec<Kind> {
    let blocks = function.blocks_of(region);
    let with_held = blocks
        .flat_map(|block| function.ops_of(block))
        .flat_map(|op| {
            let held = &function[op].regions;
            let held = held.iter().flat_map(|region| kinds(function, *region));
            std::iter::once(function[op].kind.clone()).chain(held)
        });
    with_held.collect()
}

proptest! {
    #[test]
    fn whatever_is_written_is_read_back(numbers in prop::collection::vec(any::<u32>(), 0..400)) {
        let function = Maker::function(&numbers);
        let text = written(&function);
        let again = read_here(&text);
        prop_assert_eq!(&written(&again), &text);
        prop_assert_eq!(kinds(&again, RegionId::TOP), kinds(&function, RegionId::TOP));
    }

    #[test]
    fn a_text_with_something_changed_is_read_or_refused(
        from in 0..SAMPLE.len(),
        length in 0_usize..12,
        new in "[ -~]{0,4}",
    ) {
        let mut text = SAMPLE.as_bytes().to_vec();
        let stop = (from + length).min(text.len());
        text.splice(from..stop, new.bytes());
        if let Ok(text) = String::from_utf8(text) {
            let _ = read(&text, &spaces());
        }
    }
}
