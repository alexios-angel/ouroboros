//! The operations a function is made of, each written down once.
//!
//! A dialect is a table below. An entry gives what the operation carries, its
//! name in the text form, the names of what it reads and makes (`*` before a
//! name says any number of them), and what it does besides making its
//! results. From the table come the enum a pass matches on, the text form
//! and the Python classes. So a new operation is one entry here, and then
//! the compiler names every `match` that has to decide about it.

use crate::attribute::{Attributes, Name, Property};
use crate::kinds::Kind;
use crate::place::Place;
use ouro_core::number::Number;

/// What an operation does besides making its results.
#[derive(Clone, Copy, PartialEq, Eq, Hash, Debug)]
pub enum Does {
    /// Nothing: it is dead once nothing reads its results.
    Computes,
    /// Something, so it stays when nothing reads its results.
    Acts,
    /// It ends a block.
    Ends,
}

impl Does {
    /// The one word for it.
    #[must_use]
    pub const fn name(self) -> &'static str {
        match self {
            Self::Computes => "computes",
            Self::Acts => "acts",
            Self::Ends => "ends",
        }
    }
}

/// One thing an operation carries, as its table has it.
#[derive(Clone, Copy, PartialEq, Eq, Debug)]
pub struct Carried {
    /// Its name in the text form.
    pub name: &'static str,
    /// What it holds, in a word: `address`, `places`, `text`.
    pub holds: &'static str,
    /// Whether an operation may go without it.
    pub optional: bool,
}

/// One entry of a table, for whoever needs its words and not its value.
#[derive(Clone, Copy, PartialEq, Eq, Debug)]
pub struct Described {
    /// Its name in the text form, the dialect's name first: `pcode.load`.
    pub name: &'static str,
    /// Its name in the enum of its dialect: `Load`.
    pub variant: &'static str,
    /// What each value it reads is, in order.
    pub operands: &'static [&'static str],
    /// What each value it makes is, in order.
    pub results: &'static [&'static str],
    /// What it carries, in order.
    pub properties: &'static [Carried],
    /// What it does besides making its results.
    pub does: Does,
    /// What the table says of it.
    pub about: &'static str,
}

/// The name of a property: what the table gives it, or the name of the field.
macro_rules! property_name {
    ($field:ident) => {
        stringify!($field)
    };
    ($field:ident $name:literal) => {
        $name
    };
}

/// Makes the enum of one dialect from its table.
macro_rules! dialect {
    (
        $(#[$about:meta])*
        $dialect:ident {$(
            $(#[doc = $doc:literal])+
            $op:ident $({$($field:ident $(as $property:literal)?: $ty:ty),* $(,)?})?
                = $name:literal ($($operand:literal),*) -> ($($result:literal),*), $does:ident;
        )*}
    ) => {
        $(#[$about])*
        #[derive(Clone, PartialEq, Eq, Hash, Debug)]
        #[allow(missing_docs, reason = "a field is what the property of its name is")]
        pub enum $dialect {
            $($(#[doc = $doc])+ $op $({$($field: $ty),*})?,)*
        }

        impl $dialect {
            /// The table, in the order it is written.
            pub const ALL: &'static [Described] = &[$(
                Described {
                    name: $name,
                    variant: stringify!($op),
                    operands: &[$($operand),*],
                    results: &[$($result),*],
                    properties: &[$($(Carried {
                        name: property_name!($field $($property)?),
                        holds: <$ty as Property>::HOLDS,
                        optional: <$ty as Property>::OPTIONAL,
                    }),*)?],
                    does: Does::$does,
                    about: concat!($($doc, "\n"),+),
                },
            )*];

            /// Its name in the text form.
            #[must_use]
            pub const fn name(&self) -> &'static str {
                match self {
                    $(Self::$op { .. } => $name,)*
                }
            }

            /// What it does besides making its results.
            #[must_use]
            pub const fn does(&self) -> Does {
                match self {
                    $(Self::$op { .. } => Does::$does,)*
                }
            }

            /// What it carries, by the names the text form has for it.
            #[must_use]
            pub fn properties(&self) -> Attributes {
                let mut found = Attributes::new();
                match self {
                    $(Self::$op $({$($field),*})? => {
                        $($(found.extend(
                            $field.to_attr().map(|attr| (property_name!($field $($property)?).into(), attr)),
                        );)*)?
                    })*
                }
                found
            }

            /// The operation of a name, with what it carries taken out of
            /// `held`. None when the dialect has no operation of that name.
            ///
            /// # Errors
            ///
            /// The name of the property that is missing, or is something else
            /// than the operation carries there.
            pub fn read(name: &str, held: &mut Attributes) -> Option<Result<Self, &'static str>> {
                match name {
                    $($name => {
                        $($(let $field = match take(held, property_name!($field $($property)?)) {
                            Ok(found) => found,
                            Err(missing) => return Some(Err(missing)),
                        };)*)?
                        Some(Ok(Self::$op $({$($field),*})?))
                    })*
                    _ => None,
                }
            }
        }

        impl PartialEq<$dialect> for Kind {
            fn eq(&self, other: &$dialect) -> bool {
                matches!(self, Self::$dialect(held) if held == other)
            }
        }

        impl From<$dialect> for Kind {
            fn from(held: $dialect) -> Self {
                Self::$dialect(held)
            }
        }
    };
}

/// Take the property `name` out of what was read.
fn take<T: Property>(held: &mut Attributes, name: &'static str) -> Result<T, &'static str> {
    let at = held.iter().position(|(found, _)| &**found == name);
    let attr = at.map(|at| held.remove(at).1);
    T::from_attr(attr).ok_or(name)
}

dialect! {
    /// What p-code is decoded to besides its computations, and what the
    /// steps to SSA form make of it.
    Pcode {
        /// A number.
        Const { value: Number } = "pcode.const" () -> ("result"), Computes;
        /// Whether a flag is set, as the one bit a branch wants.
        Bool = "pcode.bool" ("input") -> ("result"), Computes;
        /// Memory read through a pointer.
        Load = "pcode.load" ("address") -> ("result"), Acts;
        /// Memory written through a pointer.
        Store = "pcode.store" ("address", "value") -> (), Acts;
        /// What a register or a temporary holds now.
        Read { varnode: Place } = "pcode.read" () -> ("result"), Acts;
        /// A value put into a register or a temporary.
        Write { varnode: Place } = "pcode.write" ("value") -> (), Acts;
        /// What a register or a stack slot held when the function was entered.
        Input { varnode: Place } = "pcode.input" () -> ("result"), Computes;
        /// A value nothing is known about, such as a register after a call that overwrote it.
        Undef = "pcode.undef" () -> ("result"), Computes;
        /// A call of a known address.
        ///
        /// As decoded it reads and makes nothing. In SSA form `inputs` and
        /// `outputs` name the registers its arguments arrive in and those its
        /// results come back in. Once it is cut down to the arguments its
        /// callee takes, `inputs` is gone.
        Call {
            target: u64,
            inputs: Option<Vec<Place>>,
            outputs: Option<Vec<Place>>,
            reals: Option<Vec<u32>>,
            returns_real: bool,
        } = "pcode.call" ("*arguments") -> ("*res"), Acts;
        /// A call of an address that was worked out: the first operand.
        CallInd {
            inputs: Option<Vec<Place>>,
            outputs: Option<Vec<Place>>,
            reals: Option<Vec<u32>>,
            returns_real: bool,
        } = "pcode.callind" ("callee", "*arguments") -> ("*res"), Acts;
        /// Something the processor does that p-code has no operation for.
        CallOther { userop: Name } = "pcode.callother" ("*inputs") -> ("*res"), Acts;
        /// Go to one block, as decoded. It hands nothing on.
        Branch = "pcode.branch" () -> (), Ends;
        /// Go to one of two blocks by a flag, as decoded.
        CBranch = "pcode.cbranch" ("cond") -> (), Ends;
        /// A computed jump. `targets` holds the address each successor stands for.
        BranchInd { targets: Vec<u64> } = "pcode.branchind" ("target") -> (), Ends;
        /// Leave the function. In SSA form it reads the values handed back.
        Return { returns_real: bool } = "pcode.return" ("*values") -> (), Ends;
    }
}

/// What a `pcode.callother` has for a name when it stands for an instruction
/// with no p-code.
pub const NO_PCODE: &str = "unimplemented";

impl Pcode {
    /// A return as decoded.
    pub const RETURN: Self = Self::Return {
        returns_real: false,
    };

    /// A call of a known address as decoded: it reads and makes nothing yet.
    #[must_use]
    pub fn call(target: u64) -> Self {
        Self::Call {
            target,
            inputs: None,
            outputs: None,
            reals: None,
            returns_real: false,
        }
    }

    /// A call of an address that was worked out, as decoded.
    #[must_use]
    pub fn computed_call() -> Self {
        Self::CallInd {
            inputs: None,
            outputs: None,
            reals: None,
            returns_real: false,
        }
    }

    /// A call that says which registers it reads and which it sets.
    /// Anything else stays what it is.
    #[must_use]
    pub fn with_registers(mut self, reads: &[Place], sets: &[Place]) -> Self {
        if let Self::Call {
            inputs, outputs, ..
        }
        | Self::CallInd {
            inputs, outputs, ..
        } = &mut self
        {
            *inputs = Some(reads.to_vec());
            *outputs = Some(sets.to_vec());
        }
        self
    }
}

dialect! {
    /// What is known by name: objects of the stack frame and of the program,
    /// functions, and the fields of structures.
    High {
        /// The address of an object that lives in the stack frame. `offset`
        /// is counted from the stack pointer on entry.
        Var { offset: i64, size: i64 } = "high.var" () -> ("result"), Computes;
        /// The address of something in the program: a global, a function, a
        /// string. `text` is that of a string. `offset` and `size` are of a
        /// global object: how far past its start the address is, and how
        /// long it is.
        Symbol {
            address: u64,
            symbol: Name,
            text: Option<Name>,
            offset: Option<i64>,
            size: Option<i64>,
        } = "high.symbol" () -> ("result"), Computes;
        /// A call of a function known by name, with the arguments it really
        /// takes. `reals` says which of them are floating-point numbers.
        Call { callee: Name, reals: Option<Vec<u32>>, returns_real: bool }
            = "high.call" ("*arguments") -> ("*res"), Acts;
        /// A value used as a pointer to things `pointee` bytes wide.
        PtrCast { pointee: i64 } = "high.ptr_cast" ("input") -> ("result"), Computes;
        /// The address `offset` bytes into what `base` points at.
        FieldAccess { offset: i64 } = "high.field_access" ("base") -> ("result"), Computes;
        /// The address of an element of an array of elements `scale` bytes wide.
        ArrayIndex { scale: i64 } = "high.array_index" ("base", "index") -> ("result"), Computes;
        /// A value the operating system gives a name to, such as the thread's
        /// block. `text` is how C writes it, and `structure` what it points at.
        Named { text: Name, structure: Name } = "high.named" () -> ("result"), Computes;
        /// The address of a named field of the structure `base` points at.
        /// `alias` is how C writes the reading of it, when it has a name for
        /// just that, and `target` the structure the field points at.
        Member { field: Name, size: i64, alias: Name, target: Name, real: bool }
            = "high.member" ("base") -> ("result"), Computes;
    }
}

impl High {
    /// A call of the function of a name, none of whose arguments is known to
    /// be a floating-point number.
    #[must_use]
    pub fn call(callee: Name) -> Self {
        Self::Call {
            callee,
            reals: None,
            returns_real: false,
        }
    }
}

dialect! {
    /// MLIR's `cf`: branches that hand values to the blocks they lead to.
    Cf {
        /// Go to one block, handing it its arguments.
        Branch = "cf.br" ("*handed") -> (), Ends;
        /// Go to one of two blocks by a condition. `handed` is how many
        /// values each gets.
        CondBranch { handed as "operandSegmentSizes": [u32; 2] }
            = "cf.cond_br" ("cond", "*handed") -> (), Ends;
        /// Go to one of several blocks by a number, or to a default, the
        /// first. `cases` are the numbers of the others, read with their
        /// sign, and `handed` is how many values each block gets, the
        /// default too. Structuring makes every branch of its own one of
        /// these.
        Switch { handed as "case_operand_segments": Vec<u32>, cases as "case_values": Vec<i64> }
            = "cf.switch" ("flag", "*handed") -> (), Ends;
    }
}

dialect! {
    /// MLIR's `scf`: control flow that holds what it runs.
    Scf {
        /// One of two regions is run, by a condition.
        If = "scf.if" ("cond") -> ("*results"), Acts;
        /// A loop. Its first region says whether to go round again, and its
        /// second is run before each further round.
        While = "scf.while" ("*begin") -> ("*results"), Acts;
        /// One of several regions is run, by a number. The first is the default.
        IndexSwitch { cases: Vec<i64> } = "scf.index_switch" ("arg") -> ("*results"), Acts;
        /// The end of a region, giving the values the region makes.
        Yield = "scf.yield" ("*values") -> (), Ends;
        /// The end of a loop's first region, saying whether it goes round
        /// again and with what.
        Condition = "scf.condition" ("cond", "*values") -> (), Ends;
    }
}

dialect! {
    /// What structuring takes from MLIR's `arith`, `ub` and `func`.
    Upstream {
        /// A number that structuring made for itself.
        Constant { value: Number } = "arith.constant" () -> ("result"), Computes;
        /// The low bits of a number.
        TruncI = "arith.trunci" ("input") -> ("result"), Computes;
        /// Exclusive or.
        XOrI = "arith.xori" ("lhs", "rhs") -> ("result"), Computes;
        /// A number as an index, for `scf.index_switch`.
        IndexCast = "arith.index_castui" ("input") -> ("result"), Computes;
        /// A value of a way that is never taken.
        Poison = "ub.poison" () -> ("result"), Computes;
        /// The end of a block nothing can reach, after a loop that nothing leaves.
        Return = "func.return" ("*values") -> (), Ends;
    }
}
