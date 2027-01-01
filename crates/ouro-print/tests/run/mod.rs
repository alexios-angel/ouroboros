//! Runs functions on made-up values, to see whether a pass keeps what they do.
//!
//! What counts is what others can tell of a run: what it calls and with what,
//! what memory holds then, and what it gives in the end. Each call may change
//! any memory, so what is read after one is made up anew.
//!
//! Of a variable that nothing has set nothing is known, and so of what is
//! worked out of it. A pass may work such a thing out where the function did
//! not. The run ends only where others could tell what it is. Where a test asks
//! for it, what counts is what both ways have in common.

mod numbers;

use std::collections::{BTreeMap, HashMap, HashSet};
use std::hash::{DefaultHasher, Hash, Hasher};

use numbers::{Numbers, Value};
use ouro_tree::{
    Around, BlockId, CallId, Callee, Expr, ExprId, ExprKind, Label, Operator, Prefix, StmtId,
    StmtKind, SwitchId, Text, Tree, Ty, Type, Var, VarId, VarName,
};

/// How many runs each function has.
const RUNS: u64 = 24;
/// How many turns of loops a run may have, and jumps.
const TURNS: usize = 300;
/// The most tests of a run that are taken both ways, as it is not known how they
/// come out.
const OPEN: usize = 5;
/// Where the function's own variables are, those that have an address.
const FRAME: u64 = 0x7000_0000;
/// Numbers as programs have them.
const SMALL: [u64; 12] = [0, 0, 1, 1, 2, 3, 4, 7, 8, 255, 256, u64::MAX];

/// A run cannot go on: it is over, is too long, does what a processor traps,
/// or others can tell what is not known here.
pub struct Halt;

/// What others can tell of a run.
#[derive(PartialEq, Clone, Debug)]
enum Told {
    /// What is called, with what, and what memory holds then.
    Call(String, Vec<u64>, u64),
    /// What is given in the end, and what memory holds then.
    End(Value, u64),
}

/// Where the run goes on after a statement.
#[derive(Clone, Copy)]
enum Flow {
    Next,
    Break,
    Continue,
    Goto(Label),
    /// Nowhere: the function is left.
    Out,
}

#[derive(Clone, Copy)]
enum Place {
    /// A variable that has no address.
    Own(VarId),
    /// Memory at an address.
    At(u64),
}

/// A function that begins by setting each of its variables, to what a parameter
/// of its own gives, so that something is known of all it does with them.
pub fn all_set(tree: &Tree) -> Tree {
    let mut tree = tree.clone();
    let Some(body) = tree.body else {
        return tree;
    };
    let kinds = tree[body].iter().map(|stmt| tree[*stmt].kind);
    let declared = kinds.map_while(|kind| match kind {
        StmtKind::Local(var) => Some(var),
        _ => None,
    });
    let declared: Vec<_> = declared.collect();
    let start = declared.len();
    let sets = declared.into_iter();
    let sets: Vec<_> = sets.filter_map(|var| given(&mut tree, var)).collect();
    tree[body].splice(start..start, sets);
    tree
}

/// A statement that sets a variable to what a new parameter gives. None for one
/// that has a first value, or is made of several.
fn given(tree: &mut Tree, var: VarId) -> Option<StmtId> {
    let Var { ty, first, .. } = tree[var];
    let bits = tree.types.bare(ty).bits();
    let is_one = tree.types.pointee(ty).is_some() || bits.is_some_and(|bits| bits <= 64);
    if first.is_some() || !is_one {
        return None;
    }
    let param = tree.declare(VarName::Param(tree.params.len() as u32 + 1), ty);
    tree.params.push(param);
    let (place, value) = (tree.var(var), tree.read_var(param));
    let set = tree.assign(place, value);
    Some(tree.stmt(StmtKind::Expr(set)))
}

/// How a changed function first does something else than it did. None where no
/// run shows any such thing.
pub fn difference(before: &Tree, after: &Tree, around: &dyn Around) -> Option<String> {
    let before = as_found(before, after);
    let in_memory = in_memory(&before);
    (0..RUNS).find_map(|seed| {
        let [one, two] = [&before, after].map(|tree| Run::of(tree, around, &in_memory, seed));
        let pairs = one.told.iter().zip(&two.told);
        let same = pairs.take_while(|(one, two)| one == two).count();
        let both = [&one, &two].map(|run| run.told.get(same));
        // What a run would tell past where it had to halt is not known.
        let is_told = match both {
            [Some(_), Some(_)] => true,
            [Some(_), None] => one.has_ended() && two.left > 0 && !two.is_open,
            _ => false,
        };
        let is_told = is_told || one.outlasts(&two) || two.outlasts(&one);
        is_told.then(|| format!("run {seed}, {same} calls before it: {both:x?}"))
    })
}

/// A function as it was before a pass, with what the pass found out: a call that
/// changes nothing did not do so before, and a parameter that is an address was
/// given one, as what a call gives was.
fn as_found(before: &Tree, after: &Tree) -> Tree {
    let mut before = before.clone();
    for expr in before.all_exprs() {
        let ExprKind::Call(call) = before[expr].kind else {
            continue;
        };
        before[call].pure |= after[call].pure;
        if after.types.pointee(after[expr].ty).is_some() {
            before[expr].ty = after[expr].ty;
        }
    }
    // A pass adds types, and leaves those that are there at their places.
    before.types.clone_from(&after.types);
    for param in before.params.clone() {
        let ty = after[param].ty;
        if after.types.pointee(ty).is_some() {
            before[param].ty = ty;
        }
    }
    before
}

/// The variables that have an address, by which others may reach them.
fn in_memory(tree: &Tree) -> HashSet<VarId> {
    let exprs = tree.all_exprs().into_iter();
    let places = exprs.filter_map(|expr| match tree[expr].kind {
        ExprKind::Address(place) | ExprKind::Member(place, _) => tree.var_of(place),
        ExprKind::Var(var) => {
            let is_array = matches!(tree.types.get(tree[var].ty), Type::Array(..));
            is_array.then_some(var)
        }
        _ => None,
    });
    places.collect()
}

fn hash(what: impl Hash) -> u64 {
    let mut hasher = DefaultHasher::new();
    what.hash(&mut hasher);
    hasher.finish()
}

#[derive(Clone)]
struct Run<'t> {
    tree: &'t Tree,
    around: &'t dyn Around,
    numbers: Numbers<'t>,
    /// What all that is made up comes from.
    seed: u64,
    in_memory: &'t HashSet<VarId>,
    /// The bytes that were changed since the last call.
    memory: BTreeMap<u64, u8>,
    /// What the function's own variables hold, those that were set.
    vars: HashMap<VarId, u64>,
    told: Vec<Told>,
    /// How many turns and jumps it may still have.
    left: usize,
    /// How each test comes out of which that is not known, the next one last.
    ways: Vec<bool>,
    /// Whether there was one more, and the run had to halt after it.
    is_open: bool,
}

impl<'t> Run<'t> {
    /// Run a function until it ends or has to halt.
    fn of(
        tree: &'t Tree,
        around: &'t dyn Around,
        in_memory: &'t HashSet<VarId>,
        seed: u64,
    ) -> Self {
        let start = Self {
            tree,
            around,
            numbers: Numbers(&tree.types),
            seed,
            in_memory,
            memory: BTreeMap::new(),
            vars: HashMap::new(),
            told: Vec::new(),
            left: TURNS,
            ways: Vec::new(),
            is_open: false,
        };
        start.by(&[])
    }

    /// Run the function, where some tests of which nothing is known come out as
    /// told. If it has to halt after one more, that one is taken both ways.
    fn by(&self, ways: &[bool]) -> Self {
        let mut run = self.clone();
        run.ways = ways.iter().rev().copied().collect();
        // A run that halts has told what it did until then.
        let _ = run.whole();
        run.is_open &= !run.has_ended();
        if !run.is_open || ways.len() == OPEN {
            return run;
        }
        let [mut one, two] = [true, false].map(|way| self.by(&[ways, &[way]].concat()));
        let pairs = one.told.iter().zip(&two.told);
        let same = pairs.take_while(|(one, two)| one == two).count();
        one.told.truncate(same);
        one.left = one.left.min(two.left);
        one.is_open |= two.is_open;
        one
    }

    fn has_ended(&self) -> bool {
        matches!(self.told.last(), Some(Told::End(..)))
    }

    /// Whether the run goes on for ever, by all that can be seen, and another
    /// does not.
    fn outlasts(&self, other: &Self) -> bool {
        self.left == 0 && other.has_ended() && other.left > TURNS / 3 * 2
    }

    fn whole(&mut self) -> Result<(), Halt> {
        for var in &self.tree.params {
            let ty = self.tree[*var].ty;
            let given = self.made_up(var, ty);
            self.write(self.place_of(*var), given, ty)?;
        }
        let body = self.tree.body.ok_or(Halt)?;
        if matches!(self.block(body)?, Flow::Next) {
            self.end(None);
        }
        Ok(())
    }

    /// Tell of the end. The function's own variables are gone by then.
    fn end(&mut self, given: Value) {
        let left: Vec<_> = self.memory.range(..FRAME).collect();
        self.told.push(Told::End(given, hash(left)));
    }

    // Memory

    /// A value of a type, by chance.
    fn made_up(&self, what: impl Hash, ty: Ty) -> Value {
        let number = SMALL[hash((self.seed, what)) as usize % SMALL.len()];
        let is_address = matches!(self.tree.types.get(ty), Type::Pointer(_));
        if is_address && number != 0 {
            // Near to one another, so that they meet.
            return Some(0x1000 + number % 16 * 4);
        }
        self.numbers.converted(number, Ty::unsigned(64), ty)
    }

    fn place_of(&self, var: VarId) -> Place {
        if self.in_memory.contains(&var) {
            return Place::At(FRAME + 0x1000 * var.index() as u64);
        }
        Place::Own(var)
    }

    /// How far into its structure a field is, or may be where nobody knows.
    fn field_at(&self, field: ExprId, name: Text) -> u64 {
        let part = self.tree.part_of(field);
        part.map_or(self.named(name) % 0x100, |part| part.place.into())
    }

    /// The address of what has a name.
    fn named(&self, name: Text) -> u64 {
        0x1_0000 + hash(self.tree.texts.get(name)) % 0x1000 * 16
    }

    /// What a byte is where nothing has changed it since the last call.
    fn unchanged(&self, at: u64) -> u8 {
        match at % 4 {
            0 => SMALL[hash((self.seed, self.told.len(), at)) as usize % SMALL.len()] as u8,
            _ => 0,
        }
    }

    fn byte(&self, at: u64) -> u8 {
        let changed = self.memory.get(&at).copied();
        changed.unwrap_or_else(|| self.unchanged(at))
    }

    /// Set a byte. Nobody can tell that where it is what it was.
    fn set_byte(&mut self, at: u64, byte: u8) {
        self.memory.insert(at, byte);
        if byte == self.unchanged(at) {
            self.memory.remove(&at);
        }
    }

    /// What a place holds.
    fn read(&self, place: Place, ty: Ty) -> Result<Value, Halt> {
        let at = match place {
            Place::Own(var) => return Ok(self.vars.get(&var).copied()),
            Place::At(0) => return Err(Halt),
            Place::At(at) => at,
        };
        let size = self.numbers.size(ty);
        let mut bytes = [0; 8];
        for (past, byte) in (0..size).zip(&mut bytes) {
            *byte = self.byte(at.wrapping_add(past));
        }
        let value = self.numbers.loaded(u64::from_le_bytes(bytes), ty);
        Ok((size <= 8).then_some(value))
    }

    fn write(&mut self, place: Place, value: Value, ty: Ty) -> Result<(), Halt> {
        let size = self.numbers.size(ty);
        match (place, value) {
            (Place::Own(var), Some(value)) => _ = self.vars.insert(var, value),
            (Place::Own(var), None) => _ = self.vars.remove(&var),
            (Place::At(at @ 1..), Some(value)) if size <= 8 => {
                let bytes = self.numbers.stored(value, ty).to_le_bytes();
                let bytes = (0..size).zip(bytes);
                bytes.for_each(|(past, byte)| self.set_byte(at.wrapping_add(past), byte));
            }
            _ => return Err(Halt),
        }
        Ok(())
    }

    // Expressions

    /// What an expression gives, where others can tell.
    fn known(&mut self, expr: ExprId) -> Result<u64, Halt> {
        self.value(expr)?.ok_or(Halt)
    }

    /// Whether an expression holds. None where that is not known.
    fn truth(&mut self, expr: ExprId) -> Result<Option<bool>, Halt> {
        let (value, ty) = (self.value(expr)?, self.tree[expr].ty);
        let known = value.map(|value| self.numbers.is_true(value, ty));
        let told = known.or_else(|| self.ways.pop());
        self.is_open |= told.is_none();
        Ok(told)
    }

    fn place(&mut self, place: ExprId) -> Result<Place, Halt> {
        let Expr { kind, ty } = self.tree[place];
        Ok(Place::At(match kind {
            ExprKind::Var(var) => return Ok(self.place_of(var)),
            ExprKind::Global(at) => at,
            ExprKind::Outside(name) => self.named(name),
            ExprKind::Deref(address) => self.known(address)?,
            ExprKind::Element(base, index) => {
                let base = self.known(base)?;
                let index = self.numbers.number(self.known(index)?, self.tree[index].ty);
                base.wrapping_add((index as u64).wrapping_mul(self.numbers.size(ty)))
            }
            ExprKind::Member(whole, name) => match self.place(whole)? {
                Place::At(at) => at.wrapping_add(self.field_at(place, name)),
                Place::Own(_) => return Err(Halt),
            },
            _ => return Err(Halt),
        }))
    }

    fn value(&mut self, expr: ExprId) -> Result<Value, Halt> {
        let Expr { kind, ty } = self.tree[expr];
        match kind {
            ExprKind::Read(place) => self.held(place),
            ExprKind::Address(place) => self.address(place),
            ExprKind::Cast(one) | ExprKind::Implied(one) => self.converted(one, ty),
            ExprKind::Unary(op, one) => self.unary(op, one, ty),
            ExprKind::Binary(op, one, two) if op.joins() => self.joined(op, one, two),
            ExprKind::Binary(op, one, two) => {
                let values = [self.value(one)?, self.value(two)?];
                self.worked(op, values, [one, two], ty)
            }
            ExprKind::Choose(test, one, two) => match self.truth(test)? {
                Some(true) => self.converted(one, ty),
                Some(false) => self.converted(two, ty),
                None => self.unknown(&[one, two]),
            },
            ExprKind::Call(call) => self.called(expr, call),
            ExprKind::Assign(op, place, one) => self.assigned(op, place, one),
            ExprKind::Step { place, .. } => self.stepped(kind, place),
            _ => Ok(self.constant(expr)),
        }
    }

    /// What an expression gives, as a value of a type.
    fn converted(&mut self, expr: ExprId, ty: Ty) -> Result<Value, Halt> {
        let (value, from) = (self.value(expr)?, self.tree[expr].ty);
        Ok(value.and_then(|value| self.numbers.converted(value, from, ty)))
    }

    /// What needs no working out. Nothing is known here of a wide number, a
    /// list or what C has no operator for.
    fn constant(&self, expr: ExprId) -> Value {
        let Expr { kind, ty } = self.tree[expr];
        match kind {
            ExprKind::Const(bits) => Some(self.numbers.loaded(bits, ty)),
            ExprKind::Function(at) => Some(at),
            ExprKind::String(text) | ExprKind::Name(text) => Some(self.named(text)),
            _ => None,
        }
    }

    fn address(&mut self, place: ExprId) -> Result<Value, Halt> {
        match self.place(place)? {
            Place::At(at) => Ok(Some(at)),
            Place::Own(_) => Err(Halt),
        }
    }

    /// What a place holds. An array gives where it is.
    fn held(&mut self, place: ExprId) -> Result<Value, Halt> {
        let (at, ty) = (self.place(place)?, self.tree[place].ty);
        match at {
            Place::At(at) if matches!(self.tree.types.get(ty), Type::Array(..)) => Ok(Some(at)),
            _ => self.read(at, ty),
        }
    }

    /// Nothing known, as it is not known which of some ways is taken. The run
    /// goes on where none of them could have ended it, and none does more than
    /// set variables of the function's own, of which nothing is known then.
    fn unknown(&mut self, ways: &[ExprId]) -> Result<Value, Halt> {
        let mut kinds = Vec::new();
        for way in ways {
            let tree = self.tree;
            tree.each_under(*way, &mut |part| kinds.push(tree[part].kind));
        }
        for kind in kinds {
            let place = match kind {
                ExprKind::Call(_)
                | ExprKind::Deref(_)
                | ExprKind::Element(..)
                | ExprKind::Binary(Operator::Div | Operator::Rem, ..)
                | ExprKind::Assign(Some(Operator::Div | Operator::Rem), ..) => return Err(Halt),
                ExprKind::Assign(_, place, _) | ExprKind::Step { place, .. } => place,
                _ => continue,
            };
            let to = self.place(place)?;
            self.write(to, None, self.tree[place].ty)?;
        }
        Ok(None)
    }

    fn worked(
        &self,
        op: Operator,
        values: [Value; 2],
        sides: [ExprId; 2],
        ty: Ty,
    ) -> Result<Value, Halt> {
        let [Some(left), Some(right)] = values else {
            // To divide by 0 ends the run.
            let divides = matches!(op, Operator::Div | Operator::Rem);
            let may_end = divides && values[1].is_none_or(|by| by == 0);
            return (!may_end).then_some(None).ok_or(Halt);
        };
        let types = sides.map(|side| self.tree[side].ty);
        self.numbers
            .worked(op, [(left, types[0]), (right, types[1])], ty)
    }

    fn unary(&mut self, op: Prefix, one: ExprId, ty: Ty) -> Result<Value, Halt> {
        if op == Prefix::IsFalse {
            let is_so = self.truth(one)?;
            return Ok(is_so.map(|is_so| u64::from(!is_so)));
        }
        let value = self.value(one)?;
        if self.numbers.is_real(ty) {
            return Ok(value.map(|value| (-f64::from_bits(value)).to_bits()));
        }
        let number = value.map(|value| self.numbers.number(value, self.tree[one].ty));
        let number = number.map(|number| {
            if op == Prefix::Minus {
                -number
            } else {
                !number
            }
        });
        Ok(number.and_then(|number| self.numbers.fit(number, ty)))
    }

    /// `a && b` and `a || b`, which come to `b` only where `a` leaves it open.
    fn joined(&mut self, op: Operator, left: ExprId, right: ExprId) -> Result<Value, Halt> {
        let is_open = op == Operator::Both;
        let truth = match self.truth(left)? {
            None => return self.unknown(&[right]),
            Some(is_so) if is_so == is_open => self.truth(right)?,
            known => known,
        };
        Ok(truth.map(u64::from))
    }

    fn called(&mut self, expr: ExprId, call: CallId) -> Result<Value, Halt> {
        let (call, ty) = (self.tree[call], self.tree[expr].ty);
        let callee = match call.callee {
            Callee::Named(name) => self.tree.texts.get(name).to_owned(),
            Callee::Function(at) => format!("function {at:x}"),
            Callee::Value(value) => format!("*{:x}", self.known(value)?),
        };
        let given = self.tree.listed(call.arguments).iter();
        let given = given.map(|one| Ok(self.numbers.given(self.known(*one)?, self.tree[*one].ty)));
        let given = given.collect::<Result<Vec<_>, _>>()?;
        let held = hash(&self.memory);
        let made = self.made_up((self.told.len(), &callee, &given, held), ty);
        if !call.pure {
            self.told.push(Told::Call(callee, given, held));
            self.memory.clear();
        }
        if self.tree.never_returns(expr, self.around) {
            self.end(None);
            return Err(Halt);
        }
        Ok(made)
    }

    fn assigned(
        &mut self,
        op: Option<Operator>,
        place: ExprId,
        value: ExprId,
    ) -> Result<Value, Halt> {
        let (to, held) = (self.place(place)?, self.tree[place].ty);
        let made = if let Some(op) = op {
            let values = [self.read(to, held)?, self.value(value)?];
            self.worked(op, values, [place, value], held)?
        } else {
            let (given, from) = (self.value(value)?, self.tree[value].ty);
            given.and_then(|given| self.numbers.converted(given, from, held))
        };
        self.write(to, made, held)?;
        Ok(made)
    }

    fn stepped(&mut self, step: ExprKind, place: ExprId) -> Result<Value, Halt> {
        let ExprKind::Step { down, after, .. } = step else {
            return Err(Halt);
        };
        let (to, held) = (self.place(place)?, self.tree[place].ty);
        let before = self.read(to, held)?;
        let op = if down { Operator::Sub } else { Operator::Add };
        let made = before.map(|before| {
            let one = self.numbers.one_for(held);
            self.numbers.worked(op, [(before, held), one], held)
        });
        let made = made.transpose()?.flatten();
        self.write(to, made, held)?;
        Ok(if after { before } else { made })
    }

    // Statements

    /// Count one more turn or jump.
    fn count(&mut self) -> Result<(), Halt> {
        self.left = self.left.checked_sub(1).ok_or(Halt)?;
        Ok(())
    }

    fn block(&mut self, block: BlockId) -> Result<Flow, Halt> {
        let stmts = &self.tree[block];
        let mut next = 0;
        while let Some(stmt) = stmts.get(next) {
            let flow = self.stmt(*stmt)?;
            let is_there = |label| {
                let mut kinds = stmts.iter().map(|each| self.tree[*each].kind);
                kinds.position(|kind| kind == StmtKind::Label(label))
            };
            let on = match flow {
                Flow::Next => Some(next + 1),
                // No jump goes into a block: its label stands here or further
                // out.
                Flow::Goto(label) => is_there(label),
                _ => None,
            };
            let Some(on) = on else {
                return Ok(flow);
            };
            next = on;
        }
        Ok(Flow::Next)
    }

    fn stmt(&mut self, stmt: StmtId) -> Result<Flow, Halt> {
        match self.tree[stmt].kind {
            StmtKind::Local(var) => self.declared(var)?,
            StmtKind::Expr(expr) => _ = self.value(expr)?,
            StmtKind::If(test, then, other) => {
                return match self.truth(test)? {
                    Some(true) => self.block(then),
                    Some(false) => self.block(other),
                    None => self.either(then, other),
                };
            }
            StmtKind::While(..) | StmtKind::Do(..) | StmtKind::For { .. } => {
                return self.turns(stmt);
            }
            StmtKind::Switch(by, ways) => return self.switch(by, ways),
            StmtKind::Return(value) => return self.returned(value),
            StmtKind::Jump(to) => return self.gone(to),
            StmtKind::Break => return Ok(Flow::Break),
            StmtKind::Continue => return Ok(Flow::Continue),
            StmtKind::Goto(label) => {
                self.count()?;
                return Ok(Flow::Goto(label));
            }
            StmtKind::Label(_) | StmtKind::Comment(_) => {}
        }
        Ok(Flow::Next)
    }

    /// Go on after an `if` where it is not known which way that takes.
    fn either(&mut self, then: BlockId, other: BlockId) -> Result<Flow, Halt> {
        let ways = [then, other].into_iter();
        let stmts = ways.flat_map(|way| self.tree.stmts_under(way));
        let exprs = stmts.map(|stmt| match self.tree[stmt].kind {
            StmtKind::Expr(expr) | StmtKind::If(expr, ..) => Ok(expr),
            _ => Err(Halt),
        });
        let exprs: Vec<_> = exprs.collect::<Result<_, _>>()?;
        self.unknown(&exprs)?;
        Ok(Flow::Next)
    }

    fn declared(&mut self, var: VarId) -> Result<(), Halt> {
        let Some(first) = self.tree[var].first else {
            return Ok(());
        };
        let (value, ty) = (self.value(first)?, self.tree[var].ty);
        let from = self.tree[first].ty;
        let value = value.and_then(|value| self.numbers.converted(value, from, ty));
        self.write(self.place_of(var), value, ty)
    }

    /// A jump to an address tells as much as a call.
    fn gone(&mut self, to: ExprId) -> Result<Flow, Halt> {
        let to = self.known(to)?;
        let held = hash(&self.memory);
        self.told
            .push(Told::Call("jump".to_owned(), vec![to], held));
        Ok(Flow::Out)
    }

    fn returned(&mut self, value: Option<ExprId>) -> Result<Flow, Halt> {
        let gives = self.tree.gives;
        let given = match value {
            Some(value) => {
                let (given, from) = (self.known(value)?, self.tree[value].ty);
                self.numbers.converted(given, from, gives)
            }
            None => None,
        };
        self.end(given);
        Ok(Flow::Out)
    }

    fn turns(&mut self, stmt: StmtId) -> Result<Flow, Halt> {
        let (test, step, body) = match self.tree[stmt].kind {
            StmtKind::While(test, body) | StmtKind::Do(body, test) => (Some(test), None, body),
            StmtKind::For {
                first,
                test,
                step,
                body,
            } => {
                if let Some(first) = first {
                    self.stmt(first)?;
                }
                (test, step, body)
            }
            _ => return Err(Halt),
        };
        // A `do` begins with a turn.
        let mut is_asked = !matches!(self.tree[stmt].kind, StmtKind::Do(..));
        loop {
            self.count()?;
            if let Some(test) = test
                && is_asked
                && !self.truth(test)?.ok_or(Halt)?
            {
                return Ok(Flow::Next);
            }
            is_asked = true;
            match self.block(body)? {
                Flow::Next | Flow::Continue => {}
                Flow::Break => return Ok(Flow::Next),
                flow => return Ok(flow),
            }
            if let Some(step) = step {
                self.value(step)?;
            }
        }
    }

    fn switch(&mut self, by: ExprId, ways: SwitchId) -> Result<Flow, Halt> {
        let number = self.numbers.number(self.known(by)?, self.tree[by].ty);
        let ways = &self.tree[ways];
        let found = ways.arms.iter();
        let found = found.take_while(|arm| !arm.numbers.contains(&number));
        let arms = ways.arms.iter().map(|arm| arm.body).chain([ways.default]);
        for arm in arms.skip(found.count()) {
            match self.block(arm)? {
                Flow::Next => {}
                Flow::Break => return Ok(Flow::Next),
                flow => return Ok(flow),
            }
        }
        Ok(Flow::Next)
    }
}
