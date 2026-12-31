//! Each rule of `simplify`, shown by what it does to an example.
//!
//! On the left is a computation and on the right what the rules leave of it.
//! An operation is written by its name. Any other word is an argument of the
//! function. A truth value is one byte wide and everything else four, unless a
//! width follows after a colon.

use chumsky::prelude::*;
use rustc_hash::FxHashMap;

use crate::Group;
use crate::function::testing::OTHER;
use crate::function::{BlockId, Function, NewOp, ValueId};
use crate::kinds::is_truth;
use crate::rewrite::{Apply, run_rules};
use ouro_core::Opcode;
use ouro_core::number::Number;

/// What does nothing goes, and a constant goes to the right.
const ARITHMETIC: &str = "
COPY(x) => x
INT_ADD(2, 3) => 5
INT_ADD(x, 0) => x
INT_ADD(0, x) => x
INT_ADD(1, x) => INT_ADD(x, 1)
INT_ADD(INT_ADD(x, 1), 2) => INT_ADD(x, 3)
INT_ADD(INT_ADD(x, 1), 0xffffffff) => x
INT_ADD(INT_ADD(x, y), 2) => INT_ADD(INT_ADD(x, y), 2)
INT_SUB(x, 0) => x
INT_SUB(x, x) => 0
INT_SUB(x, 1) => INT_ADD(x, 0xffffffff)
INT_SUB(1, x) => INT_SUB(1, x)
INT_MULT(x, 0) => 0
INT_MULT(x, 1) => x
INT_MULT(2, x) => INT_MULT(x, 2)
INT_AND(x, 0) => 0
INT_AND(x, 0xffffffff) => x
INT_AND(x, x) => x
INT_AND(1, x) => INT_AND(x, 1)
INT_OR(x, 0) => x
INT_OR(x, x) => x
INT_OR(1, x) => INT_OR(x, 1)
INT_XOR(x, 0) => x
INT_XOR(x, x) => 0
INT_XOR(1, x) => INT_XOR(x, 1)
INT_LEFT(x, 0) => x
INT_RIGHT(x, 0) => x
INT_SRIGHT(x, 0) => x
INT_LEFT(1, x) => INT_LEFT(1, x)
INT_CARRY(x, 0) => 0:1
INT_CARRY(1, x) => INT_CARRY(x, 1)
INT_SCARRY(x, 0) => 0:1
INT_SCARRY(1, x) => INT_SCARRY(x, 1)
INT_SBORROW(x, 0) => 0:1
INT_SBORROW(0, x) => INT_SBORROW(0, x)
";

/// A truth is worked out from as few others as will do.
const TRUTHS: &str = "
BOOL_AND(p:1, 0:1) => 0:1
BOOL_AND(p:1, 1:1) => BOOL_AND(p:1, 1:1)
BOOL_AND(p:1, p:1) => p:1
BOOL_AND(1:1, INT_CARRY(x, y)) => INT_CARRY(x, y)
BOOL_OR(p:1, 0:1) => p:1
BOOL_OR(p:1, p:1) => p:1
BOOL_OR(1:1, p:1) => BOOL_OR(p:1, 1:1)
BOOL_XOR(p:1, 0:1) => p:1
BOOL_XOR(p:1, p:1) => 0:1
BOOL_XOR(1:1, p:1) => BOOL_XOR(p:1, 1:1)
BOOL_NEGATE(BOOL_NEGATE(INT_CARRY(x, y))) => INT_CARRY(x, y)
BOOL_NEGATE(BOOL_NEGATE(p:1)) => BOOL_NEGATE(BOOL_NEGATE(p:1))
BOOL_NEGATE(INT_EQUAL(x, y)) => INT_NOTEQUAL(x, y)
BOOL_NEGATE(INT_NOTEQUAL(x, y)) => INT_EQUAL(x, y)
BOOL_NEGATE(INT_LESS(x, y)) => INT_LESSEQUAL(y, x)
BOOL_NEGATE(INT_LESSEQUAL(x, y)) => INT_LESS(y, x)
BOOL_NEGATE(INT_SLESS(x, y)) => INT_SLESSEQUAL(y, x)
BOOL_NEGATE(INT_SLESSEQUAL(x, y)) => INT_SLESS(y, x)
BOOL_NEGATE(FLOAT_EQUAL(x, y)) => FLOAT_NOTEQUAL(x, y)
BOOL_NEGATE(FLOAT_NOTEQUAL(x, y)) => FLOAT_EQUAL(x, y)
BOOL_NEGATE(FLOAT_LESS(x, y)) => BOOL_NEGATE(FLOAT_LESS(x, y))
";

/// The flags of a processor are read as the comparison they stand for.
const COMPARISONS: &str = "
INT_EQUAL(x, x) => 1:1
INT_NOTEQUAL(x, x) => 0:1
INT_EQUAL(1, x) => INT_EQUAL(x, 1)
INT_EQUAL(INT_CARRY(x, y), 1:1) => INT_CARRY(x, y)
INT_EQUAL(INT_CARRY(x, y), 0:1) => BOOL_NEGATE(INT_CARRY(x, y))
INT_EQUAL(INT_CARRY(x, y), 2:1) => 0:1
INT_NOTEQUAL(INT_CARRY(x, y), 1:1) => BOOL_NEGATE(INT_CARRY(x, y))
INT_NOTEQUAL(INT_CARRY(x, y), 0:1) => INT_CARRY(x, y)
INT_NOTEQUAL(INT_CARRY(x, y), 2:1) => 1:1
INT_EQUAL(p:1, 2:1) => INT_EQUAL(p:1, 2:1)
INT_EQUAL(INT_ADD(x, 3), 5) => INT_EQUAL(x, 2)
INT_NOTEQUAL(INT_ADD(x, 5), 3) => INT_NOTEQUAL(x, 0xfffffffe)
INT_EQUAL(INT_SUB(x, y), 0) => INT_EQUAL(x, y)
INT_NOTEQUAL(INT_XOR(x, y), 0) => INT_NOTEQUAL(x, y)
INT_EQUAL(INT_XOR(x, y), 1) => INT_EQUAL(INT_XOR(x, y), 1)
INT_NOTEQUAL(INT_SBORROW(x, y), INT_SLESS(INT_SUB(x, y), 0)) => INT_SLESS(x, y)
INT_NOTEQUAL(INT_SLESS(INT_SUB(x, y), 0), INT_SBORROW(x, y)) => INT_SLESS(x, y)
INT_EQUAL(INT_SBORROW(x, y), INT_SLESS(INT_SUB(x, y), 0)) => INT_SLESSEQUAL(y, x)
INT_NOTEQUAL(INT_SBORROW(x, 5), INT_SLESS(INT_SUB(x, 5), 0)) => INT_SLESS(x, 5)
INT_NOTEQUAL(INT_SBORROW(INT_ADD(x, 1), 5), INT_SLESS(INT_SUB(INT_ADD(x, 1), 5), 0)) => INT_SLESS(INT_ADD(x, 1), 5)
INT_LESS(x, 0) => 0:1
INT_LESS(x, x) => 0:1
INT_LESS(x, 1) => INT_EQUAL(x, 0)
INT_LESS(0, x) => INT_NOTEQUAL(x, 0)
INT_LESS(1, x) => INT_LESS(1, x)
INT_LESS(x, 2) => INT_LESS(x, 2)
BOOL_OR(INT_EQUAL(x, y), INT_LESS(x, y)) => INT_LESSEQUAL(x, y)
BOOL_OR(INT_SLESS(x, y), INT_EQUAL(y, x)) => INT_SLESSEQUAL(x, y)
BOOL_OR(INT_EQUAL(x, z), INT_LESS(x, y)) => BOOL_OR(INT_EQUAL(x, z), INT_LESS(x, y))
BOOL_OR(INT_EQUAL(INT_ADD(x, 1), 5), INT_LESS(INT_ADD(x, 1), 5)) => INT_LESSEQUAL(INT_ADD(x, 1), 5)
BOOL_OR(INT_EQUAL(INT_SUB(x, y), 0), INT_SLESS(INT_SUB(x, y), 0)) => INT_SLESSEQUAL(INT_SUB(x, y), 0)
BOOL_AND(INT_NOTEQUAL(x, y), INT_LESSEQUAL(x, y)) => INT_LESS(x, y)
BOOL_AND(INT_SLESSEQUAL(x, y), INT_NOTEQUAL(y, x)) => INT_SLESS(x, y)
BOOL_AND(INT_NOTEQUAL(x, y), INT_LESS(x, y)) => BOOL_AND(INT_NOTEQUAL(x, y), INT_LESS(x, y))
";

/// A part of a value is taken from what the value was made of.
const PARTS: &str = "
INT_ZEXT(INT_ZEXT(x:1):2) => INT_ZEXT(x:1)
INT_SEXT(INT_ZEXT(x:1):2) => INT_ZEXT(x:1)
INT_SEXT(INT_SEXT(x:1):2) => INT_SEXT(x:1)
INT_ZEXT(INT_SEXT(x:1):2) => INT_ZEXT(INT_SEXT(x:1):2)
PIECE(0, x):8 => INT_ZEXT(x):8
PIECE(SUBPIECE(x:8, 4), SUBPIECE(x:8, 0)):8 => x:8
PIECE(SUBPIECE(x:8, 0), SUBPIECE(x:8, 4)):8 => PIECE(SUBPIECE(x:8, 0), SUBPIECE(x:8, 4)):8
PIECE(SUBPIECE(x:9, 4), SUBPIECE(x:9, 0)):8 => SUBPIECE(x:9, 0):8
PIECE(SUBPIECE(x:16, 8), SUBPIECE(x:16, 4)):8 => SUBPIECE(x:16, 4):8
PIECE(SUBPIECE(x:16, 8), SUBPIECE(x:16, 0)):8 => PIECE(SUBPIECE(x:16, 8), SUBPIECE(x:16, 0)):8
PIECE(SUBPIECE(x:16, 4), SUBPIECE(y:16, 0)):8 => PIECE(SUBPIECE(x:16, 4), SUBPIECE(y:16, 0)):8
PIECE(SUBPIECE(x:16, 12), PIECE(SUBPIECE(x:16, 8), PIECE(SUBPIECE(x:16, 4), SUBPIECE(x:16, 0)):8):12):16 => x:16
SUBPIECE(x, 0) => x
SUBPIECE(x:8, 0) => SUBPIECE(x:8, 0)
SUBPIECE(PIECE(x, y):8, 0) => y
SUBPIECE(PIECE(x, y):8, 1):1 => SUBPIECE(y, 1):1
SUBPIECE(PIECE(x, y):8, 2) => SUBPIECE(PIECE(x, y):8, 2)
SUBPIECE(PIECE(x, y):8, 4) => x
SUBPIECE(PIECE(x, y):8, 5):1 => SUBPIECE(x, 1):1
SUBPIECE(INT_ZEXT(x):8, 0) => x
SUBPIECE(INT_ZEXT(x):8, 1):1 => SUBPIECE(x, 1):1
SUBPIECE(INT_ZEXT(x:1):8, 0) => INT_ZEXT(x:1)
SUBPIECE(INT_SEXT(x:1):8, 0) => INT_SEXT(x:1)
SUBPIECE(INT_ZEXT(x):8, 2) => SUBPIECE(INT_ZEXT(x):8, 2)
SUBPIECE(INT_ZEXT(x):8, 4) => 0
SUBPIECE(INT_SEXT(x):8, 4) => SUBPIECE(INT_SEXT(x):8, 4)
SUBPIECE(SUBPIECE(x:12, 4):8, 4) => SUBPIECE(x:12, 8)
SUBPIECE(INT_ADD(INT_ZEXT(x):8, INT_ZEXT(y):8):8, 0) => INT_ADD(x, y)
SUBPIECE(INT_SUB(INT_ZEXT(x):8, INT_ZEXT(y):8):8, 0) => INT_SUB(x, y)
SUBPIECE(INT_MULT(INT_ZEXT(x):8, INT_ZEXT(y):8):8, 0) => INT_MULT(x, y)
SUBPIECE(INT_AND(INT_ZEXT(x):8, INT_ZEXT(y):8):8, 0) => INT_AND(x, y)
SUBPIECE(INT_OR(INT_ZEXT(x):8, INT_ZEXT(y):8):8, 0) => INT_OR(x, y)
SUBPIECE(INT_XOR(INT_ZEXT(x):8, INT_ZEXT(y):8):8, 0) => INT_XOR(x, y)
SUBPIECE(INT_ADD(INT_ZEXT(x):8, INT_ZEXT(y):8):8, 1):1 => SUBPIECE(INT_ADD(INT_ZEXT(x):8, INT_ZEXT(y):8):8, 1):1
SUBPIECE(INT_ADD(INT_ZEXT(x):8, y:8):8, 0) => INT_ADD(x, SUBPIECE(y:8, 0))
SUBPIECE(INT_ADD(x:8, y:8):8, 0) => SUBPIECE(INT_ADD(x:8, y:8):8, 0)
SUBPIECE(INT_ADD(x:8, 1:8):8, 0) => INT_ADD(SUBPIECE(x:8, 0), 1)
SUBPIECE(INT_ADD(x:8, 0xffffffff:8):8, 0) => INT_ADD(SUBPIECE(x:8, 0), 0xffffffff)
SUBPIECE(INT_ADD(x:8, 0x100000000:8):8, 0) => SUBPIECE(INT_ADD(x:8, 0x100000000:8):8, 0)
SUBPIECE(INT_ADD(x:8, 0xffffffff7fffffff:8):8, 0) => SUBPIECE(INT_ADD(x:8, 0xffffffff7fffffff:8):8, 0)
SUBPIECE(INT_ADD(x:8, 0xffffffff80000000:8):8, 0) => INT_ADD(SUBPIECE(x:8, 0), 0x80000000)
SUBPIECE(INT_MULT(x:8, 0x100000003:8):8, 0) => INT_MULT(SUBPIECE(x:8, 0), 3)
SUBPIECE(INT_DIV(INT_ZEXT(x):8, INT_ZEXT(y):8):8, 0) => INT_DIV(x, y)
SUBPIECE(INT_REM(INT_ZEXT(x):8, INT_ZEXT(y):8):8, 0) => INT_REM(x, y)
SUBPIECE(INT_DIV(INT_ZEXT(x:2):8, INT_ZEXT(y):8):8, 0) => SUBPIECE(INT_DIV(INT_ZEXT(x:2):8, INT_ZEXT(y):8):8, 0)
SUBPIECE(INT_DIV(INT_SEXT(x):8, INT_SEXT(y):8):8, 0) => SUBPIECE(INT_DIV(INT_SEXT(x):8, INT_SEXT(y):8):8, 0)
";

/// An expression as it is written.
#[derive(Clone, Debug)]
struct Written<'a> {
    what: What<'a>,
    size: Option<u32>,
}

#[derive(Clone, Debug)]
enum What<'a> {
    Number(u64),
    Argument(&'a str),
    Computation(Opcode, Vec<Written<'a>>),
}

fn expression<'a>() -> impl Parser<'a, &'a str, Written<'a>, extra::Err<Rich<'a, char>>> {
    recursive(|expression| {
        let hexadecimal = just("0x").ignore_then(text::int(16));
        let hexadecimal = hexadecimal.map(|digits| u64::from_str_radix(digits, 16).unwrap());
        let decimal = text::int(10).map(|digits: &str| digits.parse().unwrap());
        let number = hexadecimal.or(decimal).map(What::Number);
        let opcode = text::ident().try_map(|name, span| {
            let found = Opcode::ALL.iter().find(|opcode| opcode.name() == name);
            found.ok_or_else(|| Rich::custom(span, "no operation has this name"))
        });
        let inputs = expression.separated_by(just(", ")).collect::<Vec<_>>();
        let computation = opcode.then(inputs.delimited_by(just("("), just(")")));
        let computation = computation.map(|(opcode, inputs)| What::Computation(*opcode, inputs));
        let argument = text::ident().map(What::Argument);
        let size = just(":").ignore_then(text::int(10));
        let size = size.map(|digits: &str| digits.parse().unwrap()).or_not();
        choice((computation, number, argument))
            .then(size)
            .map(|(what, size)| Written { what, size })
    })
}

/// How wide a value is when its width isn't written.
fn usual_size(made_by: Option<Opcode>) -> u32 {
    if made_by.is_some_and(is_truth) { 1 } else { 4 }
}

/// Put what an expression is made of at the end of a block.
fn lay_out<'a>(
    function: &mut Function,
    block: BlockId,
    arguments: &mut FxHashMap<&'a str, ValueId>,
    written: &Written<'a>,
) -> ValueId {
    let made = match &written.what {
        What::Argument(name) => {
            let ty = function.int_type(written.size.unwrap_or(4));
            let new = || function.add_arg(block, ty);
            return *arguments.entry(name).or_insert_with(new);
        }
        What::Number(number) => {
            let ty = function.int_type(written.size.unwrap_or(4));
            function.make_constant(ty, Number::from(*number))
        }
        What::Computation(opcode, inputs) => {
            let input = |input| lay_out(function, block, arguments, input);
            let inputs: Vec<ValueId> = inputs.iter().map(input).collect();
            let ty = function.int_type(written.size.unwrap_or(usual_size(Some(*opcode))));
            function.make(*opcode, &inputs, ty)
        }
    };
    function.add_last(block, made);
    function.result(made)
}

/// A value written as an expression.
fn show(function: &Function, arguments: &FxHashMap<ValueId, &str>, value: ValueId) -> String {
    let maker = function.maker(value).map(|maker| &function[maker]);
    let made_by = maker.and_then(|maker| maker.kind.opcode());
    let shown = if let Some(number) = function.constant(value) {
        let plain = number < Number::from(10);
        if plain {
            format!("{number}")
        } else {
            format!("{number:#x}")
        }
    } else if let (Some(maker), Some(opcode)) = (maker, made_by) {
        let inputs = maker.operands.iter();
        let inputs: Vec<String> = inputs
            .map(|input| show(function, arguments, *input))
            .collect();
        format!("{}({})", opcode.name(), inputs.join(", "))
    } else {
        arguments[&value].to_owned()
    };
    let size = function.size_of(value).unwrap();
    if size == usual_size(made_by) {
        shown
    } else {
        format!("{shown}:{size}")
    }
}

/// What the rules leave of an expression.
fn simplified(text: &str) -> String {
    let written = expression().parse(text).into_result().unwrap();
    let mut function = Function::new(Vec::new());
    let block = function.append_block(&[]);
    let mut arguments = FxHashMap::default();
    let value = lay_out(&mut function, block, &mut arguments, &written);
    let reader = function.create(NewOp::reading(OTHER, &[value]));
    function.add_last(block, reader);
    run_rules(&mut function, &mut Apply::new(&[Group::Simplify])).unwrap();
    let names = arguments
        .into_iter()
        .map(|(name, value)| (value, name))
        .collect();
    show(&function, &names, function[reader].operands[0])
}

#[test]
fn each_example_comes_out_as_it_says() {
    let mut wrong = Vec::new();
    for example in [ARITHMETIC, TRUTHS, COMPARISONS, PARTS]
        .iter()
        .flat_map(|all| all.trim().lines())
    {
        let (given, wanted) = example.split_once(" => ").unwrap();
        let left = simplified(given);
        if left != wanted {
            wrong.push(format!("{example}, not {left}"));
        }
    }
    assert!(wrong.is_empty(), "{wrong:#?}");
}
