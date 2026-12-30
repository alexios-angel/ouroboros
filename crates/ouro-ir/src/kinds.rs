//! What an operation is.

use std::borrow::Cow;

use ouro_core::Opcode;

use crate::attribute::{Attr, Attributes, Name};
pub use crate::dialects::{Carried, Cf, Described, Does, High, NO_PCODE, Pcode, Scf, Upstream};

/// What an operation is, with all it carries but its address.
#[derive(Clone, PartialEq, Eq, Hash, Debug)]
pub enum Kind {
    /// A computation of p-code: it works one value out of its inputs and
    /// does nothing else.
    Compute(Opcode),
    /// What else p-code is made of.
    Pcode(Pcode),
    /// What is known by name.
    High(High),
    /// Branches that hand values on.
    Cf(Cf),
    /// Control flow that holds what it runs.
    Scf(Scf),
    /// What structuring needs besides.
    Upstream(Upstream),
    /// An operation this crate knows nothing of.
    Open(Box<Open>),
    /// An operation of the Python's own tree, which holds what it carries.
    Foreign(Foreign),
}

/// An operation this crate knows nothing of but what it says of itself: a
/// prototype may use what has no entry in a table yet. A pass has to take it
/// that it may do anything, unless it says that it does nothing.
#[derive(Clone, PartialEq, Eq, Hash, Debug)]
pub struct Open {
    /// Its name in the text form.
    pub name: Name,
    /// What it carries.
    pub attributes: Attributes,
    /// What it does besides making its results.
    pub does: Does,
}

/// An operation of the Python's own tree, or one of the tables that was not
/// written with all it needs.
#[derive(Clone, Copy, PartialEq, Eq, Hash, Debug)]
pub struct Foreign {
    /// Its class, by the number `passes/pcode/flat.py` gave it.
    pub class: u32,
    /// What it does besides making its results.
    pub does: Does,
}

impl PartialEq<Opcode> for Kind {
    fn eq(&self, other: &Opcode) -> bool {
        matches!(self, Self::Compute(held) if held == other)
    }
}

impl From<Opcode> for Kind {
    fn from(held: Opcode) -> Self {
        Self::Compute(held)
    }
}

impl Kind {
    /// What it does besides making its results.
    ///
    /// An operation that holds regions does what they do. That is asked of
    /// the operation, and what is said here is for one whose regions act.
    #[must_use]
    pub const fn does(&self) -> Does {
        match self {
            Self::Compute(_) => Does::Computes,
            Self::Pcode(held) => held.does(),
            Self::High(held) => held.does(),
            Self::Cf(held) => held.does(),
            Self::Scf(held) => held.does(),
            Self::Upstream(held) => held.does(),
            Self::Open(held) => held.does,
            Self::Foreign(held) => held.does,
        }
    }

    /// Its computation, when it is one.
    #[must_use]
    pub const fn opcode(&self) -> Option<Opcode> {
        match self {
            Self::Compute(opcode) => Some(*opcode),
            _ => None,
        }
    }

    /// Whether one operation of this kind may stand in for another that reads
    /// the same: it only works something out, whenever it is asked.
    pub(crate) const fn may_repeat(&self) -> bool {
        matches!(
            self,
            Self::Compute(_) | Self::Pcode(Pcode::Const { .. } | Pcode::Bool)
        )
    }

    /// Whether it is a call.
    pub(crate) const fn is_call(&self) -> bool {
        matches!(
            self,
            Self::Pcode(Pcode::Call { .. } | Pcode::CallInd { .. }) | Self::High(High::Call { .. })
        )
    }

    /// Its name in the text form, when it has an entry in a table.
    pub(crate) const fn name(&self) -> Option<&'static str> {
        match self {
            Self::Pcode(held) => Some(held.name()),
            Self::High(held) => Some(held.name()),
            Self::Cf(held) => Some(held.name()),
            Self::Scf(held) => Some(held.name()),
            Self::Upstream(held) => Some(held.name()),
            Self::Compute(_) | Self::Open(_) | Self::Foreign(_) => None,
        }
    }

    /// Its name in the text form.
    #[must_use]
    pub fn called(&self) -> Cow<'_, str> {
        match self {
            Self::Compute(opcode) => format!("pcode.{}", opcode.name().to_lowercase()).into(),
            Self::Open(held) => (&*held.name).into(),
            Self::Foreign(held) => format!("python.class_{}", held.class).into(),
            known => known.name().unwrap_or_default().into(),
        }
    }

    /// The operation of a name, with what it carries. One that has no entry in
    /// a table is an [`Open`] one, which may do anything unless `does` among
    /// what it carries says that it only `computes`, or `ends` its block.
    /// `leads` says whether it leads to a block: only what ends one does.
    ///
    /// # Errors
    ///
    /// What is missing, or is there and should not be.
    pub fn made(name: &str, mut held: Attributes, leads: bool) -> Result<Self, String> {
        let kind = match Self::read(name, &mut held) {
            Some(Ok(kind)) => kind,
            Some(Err(property)) => {
                let what = "is missing, or is something else";
                return Err(format!("`{property}` of `{name}` {what}"));
            }
            None => match computation(name) {
                Some(opcode) => opcode.into(),
                None => return Ok(open(name, held, leads)),
            },
        };
        match held.first() {
            Some((left, _)) => Err(format!("`{name}` has no `{left}`")),
            None => Ok(kind),
        }
    }

    /// Whether an operation of this kind may read and make this many values.
    pub(crate) fn takes(&self, operands: usize, results: usize) -> bool {
        match self {
            Self::Compute(opcode) => fits(opcode.inputs(), operands) && results == 1,
            Self::Open(_) | Self::Foreign(_) => true,
            known => Described::of(known).is_some_and(|(_, held)| held.takes(operands, results)),
        }
    }

    /// What it carries, by the names the text form has for it.
    #[must_use]
    pub fn properties(&self) -> Attributes {
        match self {
            Self::Pcode(held) => held.properties(),
            Self::High(held) => held.properties(),
            Self::Cf(held) => held.properties(),
            Self::Scf(held) => held.properties(),
            Self::Upstream(held) => held.properties(),
            Self::Open(held) => held.attributes.clone(),
            Self::Compute(_) | Self::Foreign(_) => Attributes::new(),
        }
    }

    /// The operation that has the entry of this name, with what it carries
    /// taken out of `held`. None when there is no such entry.
    ///
    /// # Errors
    ///
    /// The name of the property that is missing, or is something else than
    /// the operation carries there.
    pub fn read(name: &str, held: &mut Attributes) -> Option<Result<Self, &'static str>> {
        let (dialect, _) = name.split_once('.')?;
        match dialect {
            "pcode" => Pcode::read(name, held).map(|read| read.map(Self::from)),
            "high" => High::read(name, held).map(|read| read.map(Self::from)),
            "cf" => Cf::read(name, held).map(|read| read.map(Self::from)),
            "scf" => Scf::read(name, held).map(|read| read.map(Self::from)),
            _ => Upstream::read(name, held).map(|read| read.map(Self::from)),
        }
    }

    /// Every operation that has an entry in a table.
    pub fn described() -> impl Iterator<Item = &'static Described> {
        [Pcode::ALL, High::ALL, Cf::ALL, Scf::ALL, Upstream::ALL]
            .into_iter()
            .flatten()
    }
}

impl Described {
    /// The entry of an operation that has one, and its place among all of
    /// them.
    pub(crate) fn of(kind: &Kind) -> Option<(usize, &'static Self)> {
        let name = kind.name()?;
        Kind::described()
            .enumerate()
            .find(|(_, described)| described.name == name)
    }

    /// Whether an operation may read and make this many values.
    pub(crate) fn takes(&self, operands: usize, results: usize) -> bool {
        fits(self.operands, operands) && fits(self.results, results)
    }
}

/// Whether so many values go by these names, of which the last may be of any
/// number of them.
fn fits(names: &[&str], count: usize) -> bool {
    match names.split_last() {
        Some((last, before)) if last.starts_with('*') => count >= before.len(),
        _ => count == names.len(),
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

/// An operation no table has.
fn open(name: &str, mut attributes: Attributes, leads: bool) -> Kind {
    let says = [Does::Computes, Does::Ends].into_iter().find_map(|does| {
        let word = (Name::from("does"), Attr::Text(does.name().into()));
        let at = attributes.iter().position(|held| *held == word)?;
        attributes.remove(at);
        Some(does)
    });
    let does = says.unwrap_or(if leads { Does::Ends } else { Does::Acts });
    let name = name.into();
    Kind::Open(Box::new(Open {
        name,
        attributes,
        does,
    }))
}

/// Whether the two inputs of a computation may change places.
#[must_use]
pub const fn is_commutative(opcode: Opcode) -> bool {
    use Opcode::{
        BoolAnd, BoolOr, BoolXor, IntAdd, IntAnd, IntCarry, IntEqual, IntMult, IntNotEqual, IntOr,
        IntSCarry, IntXor,
    };
    matches!(
        opcode,
        IntAdd
            | IntMult
            | IntAnd
            | IntOr
            | IntXor
            | IntEqual
            | IntNotEqual
            | BoolAnd
            | BoolOr
            | BoolXor
            | IntCarry
            | IntSCarry
    )
}

/// Whether a computation's result can only be zero or one.
#[must_use]
pub const fn is_truth(opcode: Opcode) -> bool {
    use Opcode::{
        BoolAnd, BoolNot, BoolOr, BoolXor, FloatEqual, FloatLess, FloatLessEqual, FloatNan,
        FloatNotEqual, IntCarry, IntEqual, IntLess, IntLessEqual, IntNotEqual, IntSBorrow,
        IntSCarry, IntSLess, IntSLessEqual,
    };
    matches!(
        opcode,
        IntEqual
            | IntNotEqual
            | IntLess
            | IntLessEqual
            | IntSLess
            | IntSLessEqual
            | IntCarry
            | IntSCarry
            | IntSBorrow
            | BoolNot
            | BoolAnd
            | BoolOr
            | BoolXor
            | FloatEqual
            | FloatNotEqual
            | FloatLess
            | FloatLessEqual
            | FloatNan
    )
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn no_two_operations_have_one_name() {
        let mut seen = std::collections::HashSet::new();
        for described in Kind::described() {
            assert!(
                seen.insert(described.name),
                "{} is there twice",
                described.name
            );
            // A name says its dialect first, and only the last part may take any number.
            assert!(described.name.contains('.'), "{}", described.name);
            for names in [described.operands, described.results] {
                let any = names.iter().position(|name| name.starts_with('*'));
                assert!(
                    any.is_none_or(|at| at + 1 == names.len()),
                    "{}",
                    described.name
                );
            }
        }
    }

    #[test]
    fn an_operation_is_read_back_from_what_it_carries() {
        let call = High::Call {
            callee: "printf".into(),
            reals: Some(vec![1]),
            returns_real: false,
        };
        let mut held = call.properties();
        let names: Vec<_> = held.iter().map(|(name, _)| name.to_string()).collect();
        // A flag that is not set says nothing.
        assert_eq!(names, ["callee", "reals"]);
        assert_eq!(High::read("high.call", &mut held), Some(Ok(call)));
        assert!(held.is_empty());
        assert_eq!(High::read("high.nothing", &mut held), None);
        // What is missing, or is something else, is named.
        assert_eq!(High::read("high.call", &mut held), Some(Err("callee")));
        held.push(("callee".into(), Attr::Int(3)));
        assert_eq!(High::read("high.call", &mut held), Some(Err("callee")));
    }

    #[test]
    fn a_table_says_what_an_operation_does() {
        let do_that = |does, names: &[&str]| {
            for name in names {
                let described = Kind::described().find(|held| held.name == *name);
                assert_eq!(described.map(|held| held.does), Some(does), "{name}");
            }
        };
        do_that(
            Does::Computes,
            &["pcode.input", "pcode.undef", "high.var", "ub.poison"],
        );
        // A read of memory may be seen, and a call may do anything.
        do_that(
            Does::Acts,
            &["pcode.load", "pcode.store", "pcode.call", "high.call"],
        );
        do_that(
            Does::Ends,
            &["pcode.return", "cf.br", "cf.switch", "scf.yield"],
        );
    }

    #[test]
    fn a_call_says_where_it_goes_unless_that_was_worked_out() {
        let sets = |name: &str| {
            let mut held = vec![("outputs".into(), Attr::List(Vec::new()))];
            Kind::read(name, &mut held)
        };
        assert_eq!(sets("pcode.call"), Some(Err("target")));
        let Some(Ok(Kind::Pcode(Pcode::CallInd {
            inputs, outputs, ..
        }))) = sets("pcode.callind")
        else {
            panic!("a computed call may name the registers it sets");
        };
        assert_eq!((inputs, outputs), (None, Some(Vec::new())));
        // As decoded it carries nothing.
        let decoded = Kind::read("pcode.callind", &mut Vec::new());
        assert_eq!(decoded, Some(Ok(Pcode::computed_call().into())));
    }

    #[test]
    fn a_kind_is_told_by_its_operation() {
        let (sum, load) = (Kind::from(Opcode::IntAdd), Kind::from(Pcode::Load));
        assert_eq!(sum, Opcode::IntAdd);
        assert_eq!(load, Pcode::Load);
        assert_ne!(load, Opcode::Load);
        assert_eq!(Kind::from(Pcode::Store).does(), Does::Acts);
        assert_eq!(sum.opcode(), Some(Opcode::IntAdd));
        assert_eq!(Kind::from(Pcode::Undef).opcode(), None);
    }
}
