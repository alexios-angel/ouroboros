//! What a text says, whether or not a function can be made of it.

use chumsky::input::MappedInput;
use chumsky::prelude::*;
use chumsky::span::Spanned;

use super::STACK;
use super::read::Wrong;
use super::tokens::Token;
use crate::attribute::{Attr, Attributes, Name};
use crate::place::Place;
use ouro_core::number::{Number, WIDEST, low_ones};

/// The blocks between two braces.
#[derive(Clone, Debug)]
pub(super) struct Region<'a>(pub Vec<Block<'a>>);

/// A label and the operations after it. The first block may go without one.
#[derive(Clone, Debug)]
pub(super) struct Block<'a> {
    pub label: Option<Named<'a>>,
    pub arguments: Vec<(Named<'a>, Type)>,
    pub ops: Vec<Spanned<Operation<'a>>>,
}

/// An operation, whichever form it was written in.
#[derive(Clone, Debug, Default)]
pub(super) struct Operation<'a> {
    /// The names of its results, each with how many it stands for.
    pub results: Vec<(Named<'a>, u32)>,
    pub name: String,
    pub operands: Vec<Operand<'a>>,
    pub operand_types: Vec<Type>,
    pub successors: Vec<Named<'a>>,
    pub held: Attributes,
    pub regions: Vec<Region<'a>>,
    pub result_types: Vec<Type>,
}

/// The name of a value or a block with its sign, and where it stands.
pub(super) type Named<'a> = Spanned<&'a str>;

/// `%name`, or `%name#1` for one of several results.
#[derive(Clone, Copy, Debug)]
pub(super) struct Operand<'a> {
    pub name: Named<'a>,
    pub part: u32,
}

/// The type of a value.
#[derive(Clone, Copy, Debug)]
pub(super) enum Type {
    Index,
    /// A number of so many bits.
    Number(u32),
}

/// Where a branch in its short form leads, and what it hands on.
#[derive(Clone)]
struct Target<'a> {
    block: Named<'a>,
    handed: Vec<Operand<'a>>,
    types: Vec<Type>,
}

/// What a text is read with.
#[derive(Clone, Copy)]
pub(super) struct Given<'a> {
    pub text: &'a str,
    /// The names of the address spaces, by their numbers.
    pub spaces: &'a [Name],
}

type Tokens<'a> = MappedInput<'a, Token<'a>, SimpleSpan, &'a [(Token<'a>, SimpleSpan)]>;

type Errors<'a> = extra::Err<Rich<'a, Token<'a>>>;

/// What reads one part of a text. Each rule is boxed: the types of parsers
/// that are put together grow long, which makes a build slow.
type Rule<'a, T> = Boxed<'a, 'a, Tokens<'a>, T, Errors<'a>>;

/// The same before it is boxed.
trait Reads<'a, T>: Parser<'a, Tokens<'a>, T, Errors<'a>> + Clone + 'a {}

impl<'a, T, P> Reads<'a, T> for P where P: Parser<'a, Tokens<'a>, T, Errors<'a>> + Clone + 'a {}

/// The body of the one function a text has.
pub(super) fn function<'a>(
    tokens: &'a [(Token<'a>, SimpleSpan)],
    given: Given<'a>,
) -> Result<Region<'a>, Wrong> {
    let name = select! { Token::Symbol(name) => name }.labelled("a function's name");
    let nothing = sign("(").then(sign(")"));
    let short = just(Token::Word("func.func")).then(name).then(nothing);
    let generic = generic(region(given), given);
    let generic = checked(generic, Region(Vec::new()), |mut op| {
        let body = op.regions.pop();
        let body = body.filter(|_| op.name == "func.func" && op.regions.is_empty());
        body.ok_or_else(|| format!("a function expected, not `{}`", op.name))
    });
    let whole = short
        .ignore_then(region(given))
        .or(generic.labelled("a function in the generic form"));
    let end = given.text.len();
    let read = whole.parse(tokens.split_token_span((end..end).into()));
    read.into_result().map_err(|errors| {
        let first = errors.into_iter().min_by_key(|error| error.span().start);
        let first = first.expect("there is an error where a text is refused");
        Wrong {
            at: first.span().start,
            what: first.to_string(),
        }
    })
}

/// Operations and labels between braces.
fn region(given: Given<'_>) -> Rule<'_, Region<'_>> {
    recursive(|region| {
        let ops = operation(region, given).spanned().repeated().collect();
        let first = ops.clone().map(|ops| Block {
            label: None,
            arguments: Vec::new(),
            ops,
        });
        let argument = value().then_ignore(sign(":")).then(ty());
        let arguments = listed("(", argument, ")").or_not();
        let label = block_name().then(arguments).then_ignore(sign(":"));
        let others = label.then(ops).map(|((label, arguments), ops)| Block {
            label: Some(label),
            arguments: arguments.unwrap_or_default(),
            ops,
        });
        let blocks = first.then(others.repeated().collect::<Vec<_>>());
        let blocks = blocks.map(|(first, others)| {
            let first = Some(first).filter(|block| !block.ops.is_empty());
            Region(first.into_iter().chain(others).collect())
        });
        blocks.delimited_by(sign("{"), sign("}"))
    })
    .boxed()
}

fn operation<'a>(region: impl Reads<'a, Region<'a>>, given: Given<'a>) -> Rule<'a, Operation<'a>> {
    let count = sign(":").ignore_then(select! { Token::Whole(count) => count });
    let count = checked(count.or_not(), 1, |count| {
        let count = count.map_or(Ok(1), str::parse);
        count.map_err(|_| "a name stands for too many results".into())
    });
    let results = value().then(count).separated_by(sign(",")).at_least(1);
    let results = results.collect().then_ignore(sign("=")).or_not();
    let op = generic(region, given).or(branch()).or(unknown());
    let op = results.then(op.labelled("an operation"));
    op.map(|(results, op)| Operation {
        results: results.unwrap_or_default(),
        ..op
    })
    .boxed()
}

/// `"name"(%a, %b)[^to] <{properties}> ({regions}) {attributes} : (i8, i8) -> i8`
fn generic<'a>(region: impl Reads<'a, Region<'a>>, given: Given<'a>) -> Rule<'a, Operation<'a>> {
    let types = listed("(", ty(), ")");
    let held = dictionary(given);
    let operands = group((
        select! { Token::Text(name) => name },
        listed("(", operand(), ")"),
        listed("[", block_name(), "]").or_not(),
    ));
    let held = group((
        held.clone().delimited_by(sign("<"), sign(">")).or_not(),
        listed("(", region, ")").or_not(),
        held.or_not(),
    ));
    let one = ty().map(|ty| vec![ty]);
    let types = group((
        sign(":").ignore_then(types.clone()),
        sign("->").ignore_then(types.or(one)),
    ));
    group((operands, held, types))
        .map(|(read, held, types)| {
            let ((name, operands, to), (properties, regions, attributes)) = (read, held);
            let held = [properties, attributes].into_iter().flatten().flatten();
            Operation {
                results: Vec::new(),
                name,
                operands,
                operand_types: types.0,
                successors: to.unwrap_or_default(),
                held: held.collect(),
                regions: regions.unwrap_or_default(),
                result_types: types.1,
            }
        })
        .boxed()
}

/// A branch in its short form.
fn branch<'a>() -> Rule<'a, Operation<'a>> {
    let always = just(Token::Word("cf.br")).ignore_then(target());
    let always = always.map(|to| Operation {
        name: "cf.br".into(),
        operands: to.handed,
        operand_types: to.types,
        successors: vec![to.block],
        ..Operation::default()
    });
    let test = just(Token::Word("cf.cond_br")).ignore_then(operand());
    let other = sign(",").ignore_then(target());
    let either = group((test, other.clone(), other)).map(|(test, then, other)| {
        let handed = [&then, &other].map(|to| to.handed.len() as u32);
        let handed = Attr::Counts(vec![1, handed[0], handed[1]]);
        Operation {
            name: "cf.cond_br".into(),
            operands: [vec![test], then.handed, other.handed].concat(),
            operand_types: [vec![Type::Number(1)], then.types, other.types].concat(),
            successors: vec![then.block, other.block],
            held: vec![("operandSegmentSizes".into(), handed)],
            ..Operation::default()
        }
    });
    always.or(either).boxed()
}

/// `^name`, or `^name(%a, %b : i8, i8)`
fn target<'a>() -> Rule<'a, Target<'a>> {
    let operands = operand().separated_by(sign(",")).at_least(1).collect();
    let types = ty().separated_by(sign(",")).collect();
    let handed = operands.then_ignore(sign(":")).then(types);
    let handed = handed.delimited_by(sign("("), sign(")")).or_not();
    block_name()
        .then(handed)
        .map(|(block, handed)| {
            let (handed, types) = handed.unwrap_or_default();
            Target {
                block,
                handed,
                types,
            }
        })
        .boxed()
}

/// Any other operation that is not in the generic form.
fn unknown<'a>() -> Rule<'a, Operation<'a>> {
    let name = select! { Token::Word(name) if !matches!(name, "cf.br" | "cf.cond_br") => name };
    checked(name, Operation::default(), |name| {
        Err(format!("`{name}` has no short form here"))
    })
    .boxed()
}

fn sign<'a>(sign: &'static str) -> Rule<'a, Token<'a>> {
    just(Token::Sign(sign)).boxed()
}

/// Items between two brackets, with commas between them.
fn listed<'a, T: 'a>(
    open: &'static str,
    item: impl Reads<'a, T>,
    close: &'static str,
) -> Rule<'a, Vec<T>> {
    let items = item.separated_by(sign(",")).collect();
    items.delimited_by(sign(open), sign(close)).boxed()
}

/// Turn what was read into what it means. When that is nothing, say why and
/// go on with `instead`.
fn checked<'a, T: 'a, U: Clone + 'a>(
    reads: impl Reads<'a, T>,
    instead: U,
    check: impl Fn(T) -> Result<U, String> + Clone + 'a,
) -> Rule<'a, U> {
    reads
        .validate(move |read, extra, errors| {
            check(read).unwrap_or_else(|why| {
                errors.emit(Rich::custom(extra.span(), why));
                instead.clone()
            })
        })
        .boxed()
}

fn value<'a>() -> Rule<'a, Named<'a>> {
    select! { Token::Value(name) => name }
        .labelled("a value")
        .spanned()
        .boxed()
}

fn block_name<'a>() -> Rule<'a, Named<'a>> {
    select! { Token::Block(name) => name }
        .labelled("a block")
        .spanned()
        .boxed()
}

fn operand<'a>() -> Rule<'a, Operand<'a>> {
    let part = select! { Token::Hash(part) => part }.labelled("which of several results");
    let part = checked(part.or_not(), 0, |part| {
        let part = part.map_or(Ok(0), |part| part[1..].parse());
        part.map_err(|_| "which of several results expected".into())
    });
    value()
        .then(part)
        .map(|(name, part)| Operand { name, part })
        .boxed()
}

fn ty<'a>() -> Rule<'a, Type> {
    let name = select! { Token::Word(name) => name }.labelled("a type");
    checked(name, Type::Index, |name| match name {
        "index" => Ok(Type::Index),
        name => width(name).map(Type::Number),
    })
    .boxed()
}

/// How many bits a number of a type has.
fn width(ty: &str) -> Result<u32, String> {
    let bits = ty.strip_prefix('i').and_then(|bits| bits.parse().ok());
    bits.filter(|bits| (1..=WIDEST).contains(bits))
        .ok_or_else(|| format!("`{ty}` is no type of a number"))
}

/// `{name = attribute, "name" = attribute, name}`
fn dictionary(given: Given<'_>) -> Rule<'_, Attributes> {
    let name = select! {
        Token::Word(name) => Name::from(name),
        Token::Text(name) => name.into(),
    };
    let held = sign("=").ignore_then(attribute(given)).or_not();
    let held = held.map(|held| held.unwrap_or(Attr::Unit));
    listed("{", name.labelled("a name").then(held), "}").boxed()
}

fn attribute(given: Given<'_>) -> Rule<'_, Attr> {
    recursive(|attribute| {
        let bit = |value| Attr::Number {
            value,
            bits: Some(1),
        };
        let word = select! {
            Token::Word("true") => bit(Number::ONE),
            Token::Word("false") => bit(Number::ZERO),
            Token::Text(text) => Attr::Text(text.into()),
        };
        let list = listed("[", attribute, "]").map(Attr::List);
        let wrapped = whole().map(untyped);
        let known = choice((word, list, place(given), array(), number(), wrapped));
        known.or(other(given)).labelled("an attribute")
    })
    .boxed()
}

/// A number, and maybe its type.
fn number<'a>() -> Rule<'a, Attr> {
    let ty = sign(":").ignore_then(select! { Token::Word(ty) => ty }.labelled("a type"));
    let number = select! { Token::Whole(digits) => digits }.then(ty.or_not());
    checked(number, Attr::Unit, |(digits, ty)| match ty {
        None => word(digits).map(untyped),
        // An `i64` has no sign of its own, so either spelling is one.
        Some("i64") => word(digits).map(|number| Attr::Int(number as i64)),
        Some("ui64") => match u64::try_from(word(digits)?) {
            Ok(address) => Ok(Attr::Address(address)),
            Err(_) => Err("a number that is no ui64".into()),
        },
        Some(ty) => typed(digits, ty),
    })
    .boxed()
}

/// A number as wide as a machine word, with a sign or without one.
fn word(digits: &str) -> Result<i128, String> {
    let number = digits.parse().ok();
    number
        .filter(|number| (i64::MIN.into()..=u64::MAX.into()).contains(number))
        .ok_or_else(|| "a number of more than 64 bits".into())
}

/// An address is what is too large for an `i64`.
fn untyped(number: i128) -> Attr {
    i64::try_from(number).map_or(Attr::Address(number as u64), Attr::Int)
}

/// A number of any width.
fn typed(digits: &str, ty: &str) -> Result<Attr, String> {
    let bits = width(ty)?;
    let size = Number::from_str_radix(digits.trim_start_matches('-'), 10);
    let size = size.map_err(|_| "a number of more than 512 bits")?;
    let value = if digits.starts_with('-') {
        size.wrapping_neg() & low_ones(bits)
    } else {
        size
    };
    if value > low_ones(bits) {
        return Err(format!("a number that is no {ty}"));
    }
    let bits = Some(bits);
    Ok(Attr::Number { value, bits })
}

/// A number as wide as a machine word: as it is, or as xDSL writes one that
/// has no type.
fn whole<'a>() -> Rule<'a, i128> {
    let digits = select! { Token::Whole(digits) => digits };
    let wrapped = digits.delimited_by(sign("<"), sign(">"));
    let wrapped = just(Token::Hash("#builtin.int")).ignore_then(wrapped);
    checked(wrapped.or(digits).labelled("a number"), 0, word).boxed()
}

/// `#pcode.varnode<"register", 16, 4>`
fn place(given: Given<'_>) -> Rule<'_, Attr> {
    let space = select! { Token::Text(name) => name }.labelled("a space");
    let number = sign(",").ignore_then(whole());
    let place = group((space, number.clone(), number));
    let place = place.delimited_by(sign("<"), sign(">"));
    let place = just(Token::Hash("#pcode.varnode")).ignore_then(place);
    checked(place, Attr::Unit, move |(name, offset, size)| {
        let size = u32::try_from(size).map_err(|_| "a place too large")?;
        if name == STACK {
            return Ok(Attr::Place(Place::stack(offset as i64, size)));
        }
        let space = given.spaces.iter().position(|space| **space == *name);
        let space = space.ok_or_else(|| format!("there is no space \"{name}\""))?;
        let (space, offset) = (space as u32, offset as u64);
        Ok(Attr::Place(Place {
            space,
            offset,
            size,
        }))
    })
    .boxed()
}

/// `array<i32: 1, 2>`, or `array<i32>` for one of nothing
fn array<'a>() -> Rule<'a, Attr> {
    let ty = select! { Token::Word(ty @ ("i32" | "i64")) => ty };
    let numbers = whole().separated_by(sign(",")).collect::<Vec<_>>();
    let numbers = sign(":").ignore_then(numbers).or_not();
    let array = ty.then(numbers).delimited_by(sign("<"), sign(">"));
    let array = just(Token::Word("array")).ignore_then(array);
    checked(array, Attr::Unit, |(ty, numbers)| {
        let numbers = numbers.unwrap_or_default().into_iter();
        if ty == "i64" {
            return Ok(Attr::Ints(numbers.map(|number| number as i64).collect()));
        }
        let counts: Result<_, _> = numbers.map(u32::try_from).collect();
        let counts = counts.map_err(|_| "a number too large for its array")?;
        Ok(Attr::Counts(counts))
    })
    .boxed()
}

/// An attribute this crate has no form for: its text, up to the comma or the
/// bracket that ends it.
fn other(given: Given<'_>) -> Rule<'_, Attr> {
    let part = recursive(|part| {
        let inner = part.or(sign(",").ignored()).repeated();
        let within = |open, close| inner.clone().delimited_by(sign(open), sign(close));
        let plain = any().filter(|token| {
            let brackets = ["(", ")", "[", "]", "{", "}", "<", ">"];
            !matches!(token, Token::Sign(sign) if *sign == "," || brackets.contains(sign))
        });
        let brackets = choice((
            within("(", ")"),
            within("[", "]"),
            within("{", "}"),
            within("<", ">"),
        ));
        plain.ignored().or(brackets)
    });
    let span = part.repeated().at_least(1).to_span();
    span.map(move |span: SimpleSpan| Attr::Other(given.text[span.into_range()].into()))
        .boxed()
}
