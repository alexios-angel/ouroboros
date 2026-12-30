//! A function as a tree: its variables, its statements and the expressions
//! these work out.
//!
//! Everything is in lists, and one thing names another by its place there.
//! What an expression or a statement is fits into a few words that are copied,
//! so a pass can match on it and change the tree while it does. Each
//! expression has one parent, which is why one can be put in the place of
//! another by writing over it: see [`Tree::put`]. What no longer hangs on
//! [`Tree::body`] is not part of the function, and nothing frees it.
//!
//! A place (a variable, `*p`, `p->f`, `a[i]`) is an expression of its own
//! kind, told apart from the value it holds ([`ExprKind::Read`]) and from its
//! address ([`ExprKind::Address`]).
//!
//! A tree can be written down and read again (it is `Serialize` and
//! `Deserialize`): that is how a test keeps one, and how a front end that is
//! not written in Rust hands one over.

use std::ops::{Index, IndexMut};

use ouro_core::Opcode;
use ouro_core::number::Number;
use serde::{Deserialize, Serialize};
use smallvec::SmallVec;

use crate::text::{Text, Texts};
use crate::ty::{Ty, Type, Types};

macro_rules! ids {
    ($($(#[$doc:meta])* $name:ident in $list:ident: $item:ty;)*) => {$(
        $(#[$doc])*
        #[derive(Clone, Copy, PartialEq, Eq, Hash, PartialOrd, Ord, Debug, Serialize, Deserialize)]
        pub struct $name(u32);

        impl $name {
            pub(crate) const fn new(index: usize) -> Self {
                Self(index as u32)
            }

            /// Its place in its list, for a table beside the tree.
            #[must_use]
            pub const fn index(self) -> usize {
                self.0 as usize
            }
        }

        impl Index<$name> for Tree {
            type Output = $item;

            fn index(&self, id: $name) -> &$item {
                &self.$list[id.index()]
            }
        }

        impl IndexMut<$name> for Tree {
            fn index_mut(&mut self, id: $name) -> &mut $item {
                &mut self.$list[id.index()]
            }
        }
    )*};
}

ids! {
    /// An expression of a [`Tree`].
    ExprId in exprs: Expr;
    /// A statement of a [`Tree`].
    StmtId in stmts: Stmt;
    /// Some statements of a [`Tree`] that run one after the other.
    BlockId in blocks: Vec<StmtId>;
    /// A variable of a [`Tree`].
    VarId in vars: Var;
    /// What a call calls, and with what.
    CallId in calls: Call;
    /// The ways on of a `switch`.
    SwitchId in switches: Switch;
}

/// Where a jump can go to.
#[derive(Clone, Copy, PartialEq, Eq, Hash, PartialOrd, Ord, Debug, Serialize, Deserialize)]
pub struct Label(pub u32);

/// Some expressions, one after another.
#[derive(Clone, Copy, PartialEq, Eq, Hash, Default, Debug, Serialize, Deserialize)]
pub struct Exprs {
    start: u32,
    count: u32,
}

impl Exprs {
    /// How many there are.
    #[must_use]
    pub const fn len(self) -> usize {
        self.count as usize
    }

    /// Whether there is none.
    #[must_use]
    pub const fn is_empty(self) -> bool {
        self.count == 0
    }
}

/// An operator between two values. It means what C means by it, on numbers of
/// the types the two have; what is worked out of whole numbers without a sign
/// wraps around.
#[derive(Clone, Copy, PartialEq, Eq, Hash, Debug, Serialize, Deserialize)]
#[allow(missing_docs, reason = "each is the operator of its name")]
pub enum Operator {
    Add,
    Sub,
    Mul,
    Div,
    Rem,
    And,
    Or,
    Xor,
    Left,
    Right,
    Equal,
    NotEqual,
    Less,
    LessEqual,
    Greater,
    GreaterEqual,
    /// `&&`: the second is only worked out where the first holds.
    Both,
    /// `||`: the second is only worked out where the first does not hold.
    Either,
}

impl Operator {
    /// How C writes it.
    #[must_use]
    pub const fn symbol(self) -> &'static str {
        match self {
            Self::Add => "+",
            Self::Sub => "-",
            Self::Mul => "*",
            Self::Div => "/",
            Self::Rem => "%",
            Self::And => "&",
            Self::Or => "|",
            Self::Xor => "^",
            Self::Left => "<<",
            Self::Right => ">>",
            Self::Equal => "==",
            Self::NotEqual => "!=",
            Self::Less => "<",
            Self::LessEqual => "<=",
            Self::Greater => ">",
            Self::GreaterEqual => ">=",
            Self::Both => "&&",
            Self::Either => "||",
        }
    }

    /// The comparison that holds exactly when this one does not. That is so
    /// for whole numbers: a NaN is neither less than a number nor not less.
    #[must_use]
    pub const fn opposite(self) -> Option<Self> {
        Some(match self {
            Self::Equal => Self::NotEqual,
            Self::NotEqual => Self::Equal,
            Self::Less => Self::GreaterEqual,
            Self::LessEqual => Self::Greater,
            Self::Greater => Self::LessEqual,
            Self::GreaterEqual => Self::Less,
            _ => return None,
        })
    }

    /// The comparison that says the same of its two sides changed over.
    #[must_use]
    pub const fn turned_around(self) -> Option<Self> {
        Some(match self {
            Self::Equal | Self::NotEqual => self,
            Self::Less => Self::Greater,
            Self::LessEqual => Self::GreaterEqual,
            Self::Greater => Self::Less,
            Self::GreaterEqual => Self::LessEqual,
            _ => return None,
        })
    }

    /// Whether it compares two values.
    #[must_use]
    pub const fn compares(self) -> bool {
        self.opposite().is_some()
    }

    /// Whether it joins two truths: `&&` or `||`.
    #[must_use]
    pub const fn joins(self) -> bool {
        matches!(self, Self::Both | Self::Either)
    }

    /// `||` for `&&`, and the other way round: what De Morgan's laws make of
    /// it when it is turned over.
    #[must_use]
    pub const fn flipped(self) -> Self {
        match self {
            Self::Both => Self::Either,
            _ => Self::Both,
        }
    }

    /// Whether its two sides may change places.
    #[must_use]
    pub const fn commutes(self) -> bool {
        use Operator::{Add, And, Equal, Mul, NotEqual, Or, Xor};
        matches!(self, Add | Mul | And | Or | Xor | Equal | NotEqual)
    }
}

/// An operator before one value.
#[derive(Clone, Copy, PartialEq, Eq, Hash, Debug, Serialize, Deserialize)]
pub enum Prefix {
    /// `-`
    Minus,
    /// `~`: every bit turned over.
    Not,
    /// `!`: whether it does not hold.
    IsFalse,
}

/// What C has no operator for and which is written as a call of a name.
#[derive(Clone, Copy, PartialEq, Eq, Hash, Debug, Serialize, Deserialize)]
pub enum Intrinsic {
    /// The bits of a whole number read as a floating-point one.
    FromBits,
    /// The bits of a floating-point number as a whole one.
    ToBits,
    /// A computation of p-code.
    Computed(#[serde(with = "by_number")] Opcode),
}

/// Writes down a computation of p-code by the number it has there.
mod by_number {
    use ouro_core::Opcode;
    use serde::{Deserialize as _, Deserializer, Serializer, de::Error as _};

    #[expect(
        clippy::trivially_copy_pass_by_ref,
        reason = "serde hands it over like this"
    )]
    pub fn serialize<S: Serializer>(opcode: &Opcode, to: S) -> Result<S::Ok, S::Error> {
        to.serialize_u32(opcode.number())
    }

    pub fn deserialize<'de, D: Deserializer<'de>>(from: D) -> Result<Opcode, D::Error> {
        let number = u32::deserialize(from)?;
        Opcode::from_number(number).ok_or_else(|| D::Error::custom("no operation has this number"))
    }
}

/// What an expression is.
#[derive(Clone, Copy, PartialEq, Debug, Serialize, Deserialize)]
pub enum ExprKind {
    // Values.
    /// A number of up to 64 bits, as its bits; of a real one too.
    Const(u64),
    /// A wider number, by its place in [`Tree::wide`].
    Wide(u32),
    /// The address of a string, by its letters.
    String(Text),
    /// The values an array starts as. Those after them are zero.
    List(Exprs),
    /// A value known by a name: a named constant, or what a register held
    /// when the function was entered.
    Name(Text),
    /// The address of the program's function there.
    Function(u64),
    /// A value nothing gave.
    Undefined,
    /// What a place holds. An array is read as the address of its first
    /// element.
    Read(ExprId),
    /// Where a place is.
    Address(ExprId),
    /// Two values and an operator between them.
    Binary(Operator, ExprId, ExprId),
    /// An operator and the value after it.
    Unary(Prefix, ExprId),
    /// A value as another type.
    Cast(ExprId),
    /// A value as another type, which the language does unasked. It is not
    /// written.
    Implied(ExprId),
    /// The second where the first holds, and else the third. Only the one
    /// chosen is worked out.
    Choose(ExprId, ExprId, ExprId),
    /// What C has no operator for.
    Intrinsic(Intrinsic, Exprs),
    /// A call.
    Call(CallId),
    /// A place is set to a value, worked out of what it held and that value
    /// where there is an operator. Gives what the place holds then.
    Assign(Option<Operator>, ExprId, ExprId),
    /// A place is stepped on by one, or back by one.
    Step {
        /// The place.
        place: ExprId,
        /// Whether it is stepped back.
        down: bool,
        /// Whether what it held before is given, and not what it holds then.
        after: bool,
    },
    // Places.
    /// A variable of the function.
    Var(VarId),
    /// What the program has at an address.
    Global(u64),
    /// What lies outside the function and is known by a name: what its caller
    /// put on the stack, a field that C has a name for.
    Outside(Text),
    /// What an address is the address of.
    Deref(ExprId),
    /// A field of the structure that a place holds.
    Member(ExprId, Text),
    /// An element of the array an address is the start of.
    Element(ExprId, ExprId),
    /// A place made to hold a value: `(type){value}`.
    Compound(ExprId),
}

/// An expression: what it is, and the type of its value. For a place that is
/// the type of what it holds.
#[derive(Clone, Copy, PartialEq, Debug, Serialize, Deserialize)]
pub struct Expr {
    /// What it is.
    pub kind: ExprKind,
    /// The type of its value.
    pub ty: Ty,
}

/// What a call calls.
#[derive(Clone, Copy, PartialEq, Eq, Hash, Debug, Serialize, Deserialize)]
pub enum Callee {
    /// The function of a name.
    Named(Text),
    /// The program's function at an address.
    Function(u64),
    /// The function a value is the address of.
    Value(ExprId),
}

/// A call.
#[derive(Clone, Copy, PartialEq, Eq, Debug, Serialize, Deserialize)]
pub struct Call {
    /// What it calls.
    pub callee: Callee,
    /// What it hands over.
    pub arguments: Exprs,
    /// Whether it changes nothing its caller could see but what it gives. It
    /// may still read memory.
    pub pure: bool,
}

/// What a statement is.
#[derive(Clone, Copy, PartialEq, Debug, Serialize, Deserialize)]
pub enum StmtKind {
    /// A variable is declared, and set to what it starts as.
    Local(VarId),
    /// An expression worked out for what it does.
    Expr(ExprId),
    /// The function is left, with a value or without.
    Return(Option<ExprId>),
    /// What stands in the first block runs where the expression holds, and
    /// else what stands in the second.
    If(ExprId, BlockId, BlockId),
    /// A block runs again as long as an expression holds before it.
    While(ExprId, BlockId),
    /// A block runs again as long as an expression holds after it.
    Do(BlockId, ExprId),
    /// A `while` with what is done before it, and what is done after each
    /// turn.
    For {
        /// What is done first: an expression or a declaration.
        first: Option<StmtId>,
        /// Whether to go round.
        test: Option<ExprId>,
        /// What is done after each turn.
        step: Option<ExprId>,
        /// What runs again.
        body: BlockId,
    },
    /// One of several blocks runs, by a number.
    Switch(ExprId, SwitchId),
    /// Out of the loop or the `switch` it stands in.
    Break,
    /// On to the next turn of the loop it stands in.
    Continue,
    /// To where a label is.
    Goto(Label),
    /// To an address that was worked out.
    Jump(ExprId),
    /// Where jumps go to.
    Label(Label),
    /// What is said to who reads it.
    Comment(Text),
}

/// A statement.
#[derive(Clone, Copy, PartialEq, Debug, Serialize, Deserialize)]
pub struct Stmt {
    /// What it is.
    pub kind: StmtKind,
}

/// One way on of a `switch`.
#[derive(Clone, PartialEq, Eq, Debug, Serialize, Deserialize)]
pub struct Arm {
    /// The numbers it is taken for.
    pub numbers: SmallVec<[i128; 2]>,
    /// What runs. As in C, an arm that does not end in a jump goes on into
    /// the one after it.
    pub body: BlockId,
}

/// The ways on of a `switch`.
#[derive(Clone, PartialEq, Eq, Debug, Serialize, Deserialize)]
pub struct Switch {
    /// Those that are taken for some numbers.
    pub arms: Vec<Arm>,
    /// What runs for every other number. It stands last.
    pub default: BlockId,
}

/// How a variable is called.
#[derive(Clone, Copy, PartialEq, Eq, Hash, Debug, Serialize, Deserialize)]
pub enum VarName {
    /// `param_1` for the first parameter.
    Param(u32),
    /// `local_1`.
    Local(u32),
    /// `frame_18`: an object of the stack frame, by how far it lies below
    /// where the stack pointer was when the function was entered.
    Frame(u64),
    /// A name that says something.
    Known(Text),
}

/// A variable.
#[derive(Clone, Copy, PartialEq, Debug, Serialize, Deserialize)]
pub struct Var {
    /// How it is called.
    pub name: VarName,
    /// The type of what it holds.
    pub ty: Ty,
    /// What it starts as.
    pub first: Option<ExprId>,
    /// Whether it is a table that is the same on every call and only read.
    pub constant: bool,
}

/// One function.
#[derive(Clone, Default, Debug, Serialize, Deserialize)]
pub struct Tree {
    exprs: Vec<Expr>,
    lists: Vec<ExprId>,
    wide: Vec<Number>,
    calls: Vec<Call>,
    stmts: Vec<Stmt>,
    /// The first `blocks_used` of these are in use. The others are kept for
    /// the room they have.
    blocks: Vec<Vec<StmtId>>,
    blocks_used: usize,
    switches: Vec<Switch>,
    vars: Vec<Var>,
    labels: u32,
    /// The types it has.
    pub types: Types,
    /// The texts it has.
    pub texts: Texts,
    /// The type of what the function gives.
    pub gives: Ty,
    /// Its parameters, in the order it takes them.
    pub params: Vec<VarId>,
    /// Its statements. None while the tree is empty.
    pub body: Option<BlockId>,
}

impl Default for Ty {
    fn default() -> Self {
        Self::VOID
    }
}

/// Making a tree.
impl Tree {
    /// Make it empty, and keep the room it has for the next function.
    pub fn clear(&mut self) {
        self.exprs.clear();
        self.lists.clear();
        self.wide.clear();
        self.calls.clear();
        self.stmts.clear();
        self.blocks_used = 0;
        self.switches.clear();
        self.vars.clear();
        self.labels = 0;
        self.types.clear();
        self.texts.clear();
        self.gives = Ty::VOID;
        self.params.clear();
        self.body = None;
    }

    /// An expression.
    pub fn expr(&mut self, kind: ExprKind, ty: Ty) -> ExprId {
        self.exprs.push(Expr { kind, ty });
        ExprId::new(self.exprs.len() - 1)
    }

    /// Some expressions as a list.
    pub fn list(&mut self, held: &[ExprId]) -> Exprs {
        let start = self.lists.len() as u32;
        self.lists.extend_from_slice(held);
        let count = held.len() as u32;
        Exprs { start, count }
    }

    /// The expressions of a list.
    #[must_use]
    pub fn listed(&self, list: Exprs) -> &[ExprId] {
        &self.lists[list.start as usize..][..list.len()]
    }

    /// The expressions of a list, to put others in their places.
    pub fn listed_mut(&mut self, list: Exprs) -> &mut [ExprId] {
        &mut self.lists[list.start as usize..][..list.len()]
    }

    /// A number of a type, by its bits.
    pub fn constant(&mut self, number: Number, ty: Ty) -> ExprId {
        let kind = if let Ok(small) = u64::try_from(number) {
            ExprKind::Const(small)
        } else {
            self.wide.push(number);
            ExprKind::Wide(self.wide.len() as u32 - 1)
        };
        self.expr(kind, ty)
    }

    /// A small number of a type without a sign.
    pub fn number(&mut self, number: u64, ty: Ty) -> ExprId {
        self.expr(ExprKind::Const(number), ty)
    }

    /// What a place holds.
    pub fn read(&mut self, place: ExprId) -> ExprId {
        let held = self[place].ty;
        let ty = match self.types.get(held) {
            Type::Array(element, _) => self.types.pointer(element),
            _ => held,
        };
        self.expr(ExprKind::Read(place), ty)
    }

    /// Where a place is.
    pub fn address(&mut self, place: ExprId) -> ExprId {
        let ty = self.types.pointer(self[place].ty);
        self.expr(ExprKind::Address(place), ty)
    }

    /// The place an address is that of.
    pub fn deref(&mut self, address: ExprId) -> ExprId {
        let ty = self.types.pointee(self[address].ty).unwrap_or(Ty::VOID);
        self.expr(ExprKind::Deref(address), ty)
    }

    /// A value as another type.
    pub fn cast(&mut self, ty: Ty, value: ExprId) -> ExprId {
        self.expr(ExprKind::Cast(value), ty)
    }

    /// Two values and an operator between them, giving a value of a type.
    pub fn binary(&mut self, op: Operator, left: ExprId, right: ExprId, ty: Ty) -> ExprId {
        self.expr(ExprKind::Binary(op, left, right), ty)
    }

    /// An operator and the value after it.
    pub fn unary(&mut self, op: Prefix, value: ExprId) -> ExprId {
        let ty = if op == Prefix::IsFalse {
            Ty::BOOL
        } else {
            self[value].ty
        };
        self.expr(ExprKind::Unary(op, value), ty)
    }

    /// A place set to a value.
    pub fn assign(&mut self, place: ExprId, value: ExprId) -> ExprId {
        let ty = self[place].ty;
        self.expr(ExprKind::Assign(None, place, value), ty)
    }

    /// A call written by a name that C has no operator for.
    pub fn intrinsic(&mut self, name: Intrinsic, given: &[ExprId], ty: Ty) -> ExprId {
        let given = self.list(given);
        self.expr(ExprKind::Intrinsic(name, given), ty)
    }

    /// A call that gives a value of a type.
    pub fn call(&mut self, callee: Callee, arguments: &[ExprId], pure: bool, ty: Ty) -> ExprId {
        let arguments = self.list(arguments);
        self.calls.push(Call {
            callee,
            arguments,
            pure,
        });
        let call = CallId::new(self.calls.len() - 1);
        self.expr(ExprKind::Call(call), ty)
    }

    /// A variable as a place.
    pub fn var(&mut self, var: VarId) -> ExprId {
        let ty = self[var].ty;
        self.expr(ExprKind::Var(var), ty)
    }

    /// What a variable holds.
    pub fn read_var(&mut self, var: VarId) -> ExprId {
        let place = self.var(var);
        self.read(place)
    }

    /// A new variable. It is part of the function once something declares it.
    pub fn declare(&mut self, name: VarName, ty: Ty) -> VarId {
        self.vars.push(Var {
            name,
            ty,
            first: None,
            constant: false,
        });
        VarId::new(self.vars.len() - 1)
    }

    /// A statement, in no block yet.
    pub fn stmt(&mut self, kind: StmtKind) -> StmtId {
        self.stmts.push(Stmt { kind });
        StmtId::new(self.stmts.len() - 1)
    }

    /// An empty block.
    pub fn block(&mut self) -> BlockId {
        match self.blocks.get_mut(self.blocks_used) {
            Some(left) => left.clear(),
            None => self.blocks.push(Vec::new()),
        }
        self.blocks_used += 1;
        BlockId::new(self.blocks_used - 1)
    }

    /// The ways on of a `switch`.
    pub fn switch(&mut self, arms: Vec<Arm>, default: BlockId) -> SwitchId {
        self.switches.push(Switch { arms, default });
        SwitchId::new(self.switches.len() - 1)
    }

    /// A label no other statement has.
    pub fn new_label(&mut self) -> Label {
        self.labels += 1;
        Label(self.labels)
    }
}

/// Asking a tree.
impl Tree {
    /// How many expressions were made, those no longer in use among them: as
    /// long as a table beside them has to be.
    #[must_use]
    pub fn expr_count(&self) -> usize {
        self.exprs.len()
    }

    /// How many variables were made.
    #[must_use]
    pub fn var_count(&self) -> usize {
        self.vars.len()
    }

    /// How many blocks were made.
    #[must_use]
    pub const fn block_count(&self) -> usize {
        self.blocks_used
    }

    /// Every call that was made, those no longer in use among them.
    #[must_use]
    pub fn calls(&self) -> &[Call] {
        &self.calls
    }

    /// How many statements were made.
    #[must_use]
    pub fn stmt_count(&self) -> usize {
        self.stmts.len()
    }

    /// The number an expression is, by its bits.
    #[must_use]
    pub fn constant_of(&self, expr: ExprId) -> Option<Number> {
        match self[expr].kind {
            ExprKind::Const(number) => Some(Number::from(number)),
            ExprKind::Wide(at) => Some(self.wide[at as usize]),
            _ => None,
        }
    }

    /// The whole number an expression is, read with the sign its type has.
    /// None for one of more than 64 bits, and for a floating-point number.
    #[must_use]
    pub fn number_of(&self, expr: ExprId) -> Option<i128> {
        let Expr { kind, ty } = self[expr];
        let ExprKind::Const(number) = kind else {
            return None;
        };
        let ty = self.types.bare(ty);
        if ty.real_bits().is_some() {
            return None;
        }
        Some(match ty.whole() {
            Some((bits @ 1..=64, true)) => {
                let above = 64 - bits;
                i128::from((number << above) as i64 >> above)
            }
            _ => i128::from(number),
        })
    }

    /// The variable that a place is, or that a value is read from.
    #[must_use]
    pub fn var_of(&self, expr: ExprId) -> Option<VarId> {
        match self[expr].kind {
            ExprKind::Var(var) => Some(var),
            ExprKind::Read(place) => match self[place].kind {
                ExprKind::Var(var) => Some(var),
                _ => None,
            },
            _ => None,
        }
    }

    /// Have what is `other` stand where `expr` stands. `other` may be a part
    /// of `expr`. It must not be read from where it was any more.
    pub fn put(&mut self, expr: ExprId, other: ExprId) {
        self.exprs[expr.index()] = self.exprs[other.index()];
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn a_number_is_read_as_its_type_says() {
        let mut tree = Tree::default();
        let mut read = |bits, ty| {
            let number = tree.number(bits, ty);
            tree.number_of(number)
        };
        assert_eq!(read(0xff, Ty::int(8, true)), Some(-1));
        assert_eq!(read(0xff, Ty::BYTE), Some(255));
        assert_eq!(read(0xffff_ffff, Ty::INT), Some(-1));
        assert_eq!(read(0, Ty::real(64)), None);
    }
}
