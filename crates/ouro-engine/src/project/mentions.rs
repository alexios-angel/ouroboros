//! What the C of a function mentions that stands outside of it.

use ouro_ir::objects::Object;
use ouro_print::{Language, fitting, write_type};
use ouro_tree::{Callee, ExprId, ExprKind, Operator, Text, Tree, Ty, Type};
use rustc_hash::FxHashSet;

use super::needs::is_in_ouro;
use crate::ground::Ground;

/// How far an address is followed back to what it is counted from.
const DEEP: u32 = 8;

/// What a function or something in memory mentions, each thing once and in
/// order.
#[derive(Default)]
pub(crate) struct Mentions {
    /// Functions of the program, by their numbers.
    pub functions: Box<[u32]>,
    pub globals: Box<[Global]>,
    /// Functions of libraries, and operations of the processor.
    pub outside: Box<[Outside]>,
    /// The types it calls by a name of their own.
    pub types: Box<[Box<str>]>,
}

/// Something that the program has in memory.
#[derive(Clone, Copy, PartialEq, Eq, PartialOrd, Ord, Debug)]
pub(crate) struct Global {
    pub address: u64,
    pub size: u64,
    /// What somebody takes the numbers in it for.
    pub holds: Option<Ty>,
}

/// A function that is known by its name.
#[derive(Clone, PartialEq, Eq, PartialOrd, Ord, Debug)]
pub(crate) struct Outside {
    pub name: Box<str>,
    /// How many bits it gives, as the C reads it: 0 for nothing.
    pub bits: u32,
    /// The type of that.
    pub gives: Box<str>,
}

impl Mentions {
    /// What the tree of the function at an address mentions.
    pub fn of(tree: &Tree, entry: u64, ground: &Ground<'_>) -> Self {
        let mut found = Found::default();
        let mut types = types_around(tree, entry);
        for expr in tree.all_exprs() {
            let ty = tree[expr].ty;
            // Most are numbers, which have no name.
            if ty.bits().is_none() {
                types.insert(ty);
            }
            match tree[expr].kind {
                ExprKind::Function(address) => found.function(address, ground),
                ExprKind::Global(_) => found.globals.extend(global_of(tree, expr)),
                ExprKind::Cast(from) => found.globals.extend(taken_for(tree, from, ty)),
                ExprKind::Outside(name) => found.variable(tree.texts.get(name)),
                ExprKind::Call(call) => match tree[call].callee {
                    Callee::Function(address) => found.function(address, ground),
                    Callee::Named(name) => found.named(tree, name, ty),
                    Callee::Value(_) => {}
                },
                _ => {}
            }
        }
        Self {
            types: names_of(tree, &types),
            ..found.mentions(ground)
        }
    }
}

/// What was found so far, in any order.
#[derive(Default)]
pub(crate) struct Found {
    /// Where the functions start.
    functions: Vec<u64>,
    globals: Vec<Global>,
    outside: Vec<Outside>,
}

impl Found {
    /// The function at an address. One that only leads to a library is no part
    /// of the program's source, and goes by the name of the library's.
    pub fn function(&mut self, address: u64, ground: &Ground<'_>) {
        match ground.library_at(address) {
            Some(name) => self.outside(name),
            None => self.functions.push(address),
        }
    }

    /// Something in memory that somebody takes for nothing.
    pub fn global(&mut self, whole: Object) {
        self.globals.push(Global {
            address: whole.address,
            size: whole.size,
            holds: None,
        });
    }

    /// What is known by its name, if that is a variable of a library. Any other is
    /// declared nowhere.
    fn variable(&mut self, name: &str) {
        if ouro_library::variable(name).is_some() {
            self.outside(name);
        }
    }

    /// Something that a library has, of which nobody reads what it gives.
    pub fn outside(&mut self, name: &str) {
        self.outside.push(Outside {
            name: fitting(name, Language::C).into(),
            bits: 0,
            gives: "uint64_t".into(),
        });
    }

    fn named(&mut self, tree: &Tree, name: Text, gives: Ty) {
        let mut ty = String::new();
        write_type(tree, gives, &mut ty);
        self.outside.push(Outside {
            name: fitting(tree.texts.get(name), Language::C).into(),
            bits: gives.bits().unwrap_or(0),
            gives: ty.into(),
        });
    }

    /// All of it but for the types.
    pub fn mentions(mut self, ground: &Ground<'_>) -> Mentions {
        let numbers = self.functions.iter();
        let numbers = numbers.filter_map(|start| ground.functions.index_of(*start));
        let mut numbers: Vec<u32> = numbers.map(|number| number as u32).collect();
        numbers.sort_unstable();
        numbers.dedup();
        self.globals.sort_unstable();
        self.globals.dedup();
        self.outside.sort_unstable();
        self.outside.reverse();
        self.outside.dedup_by(|one, other| one.name == other.name);
        Mentions {
            functions: numbers.into(),
            globals: self.globals.into(),
            outside: self.outside.into(),
            types: Box::default(),
        }
    }
}

/// What the program has in memory where an expression says.
fn global_of(tree: &Tree, place: ExprId) -> Option<Global> {
    let ExprKind::Global(address) = tree[place].kind else {
        return None;
    };
    Some(Global {
        address,
        size: size_of(tree, tree[place].ty),
        holds: None,
    })
}

/// What is in memory that an address is counted from which is made the address
/// of a number: that says what the numbers there are.
fn taken_for(tree: &Tree, address: ExprId, ty: Ty) -> Option<Global> {
    let holds = tree.types.pointee(ty).filter(|to| is_element(*to))?;
    let global = counted_from(tree, address, DEEP)?;
    Some(Global {
        holds: Some(holds),
        ..global
    })
}

fn counted_from(tree: &Tree, address: ExprId, deep: u32) -> Option<Global> {
    let deep = deep.checked_sub(1)?;
    let from = |address| counted_from(tree, address, deep);
    match tree[address].kind {
        ExprKind::Cast(inner) | ExprKind::Implied(inner) => from(inner),
        ExprKind::Binary(Operator::Add, one, other) => from(one).or_else(|| from(other)),
        ExprKind::Address(place) => global_of(tree, place),
        // What a number holds is not where it is.
        ExprKind::Read(place) => {
            let global = global_of(tree, place);
            global.filter(|global| !is_number(global.size))
        }
        _ => None,
    }
}

/// Whether what is in memory can be written as numbers of a type.
const fn is_element(ty: Ty) -> bool {
    matches!(ty.whole(), Some((8 | 16 | 32 | 64 | 128, _)))
        || matches!(ty.real_bits(), Some(32 | 64))
}

/// Whether something with so many bytes is one number. All else is an array.
pub(crate) const fn is_number(size: u64) -> bool {
    matches!(size, 1 | 2 | 4 | 8)
}

/// The types of what the function at an address takes and gives, and of what is
/// in the structures that it has itself.
fn types_around(tree: &Tree, entry: u64) -> FxHashSet<Ty> {
    let takes = tree.params.iter().map(|param| tree[*param].ty);
    let parts = tree.layouts_of(entry).flat_map(|layout| &layout.parts);
    let parts = parts.map(|part| part.ty);
    takes.chain(parts).chain([tree.gives]).collect()
}

/// The names of its own that a tree has for types. A callee may take the
/// address of a structure that leads to others: one that the function has
/// nothing of is not named.
fn names_of(tree: &Tree, types: &FxHashSet<Ty>) -> Box<[Box<str>]> {
    let used = types.iter().flat_map(|ty| tree.types.names_in(*ty));
    let used: FxHashSet<Text> = used.collect();
    let names = tree.types.names();
    let names = names.filter(|name| used.contains(name) || !tree.has_layout(*name));
    let names = names.map(|name| tree.texts.get(name));
    let names = names.filter(|name| !is_in_ouro(name));
    let mut names: Vec<Box<str>> = names.map(Into::into).collect();
    names.sort_unstable();
    names.dedup();
    names.into()
}

/// How many bytes something in memory has.
fn size_of(tree: &Tree, ty: Ty) -> u64 {
    match tree.types.get(ty) {
        Type::Array(element, count) => count * size_of(tree, element),
        _ => u64::from(ty.bits().unwrap_or(0).div_ceil(8)),
    }
}

#[cfg(test)]
mod tests {
    use ouro_tree::{Part, PartName, StmtKind, VarName};

    use super::*;
    use crate::testing::{CODE, CONSTANTS, ground};

    /// What a function takes the numbers in something of so many bytes for,
    /// which makes an address out of its own.
    fn held(size: u64, make: impl Fn(&mut Tree, ExprId) -> ExprId) -> Vec<Option<Ty>> {
        let mut tree = Tree::default();
        let bytes = tree.types.add(Type::Array(Ty::BYTE, size));
        let (ty, is_one) = match size {
            8 => (Ty::unsigned(64), true),
            _ => (bytes, false),
        };
        let place = tree.expr(ExprKind::Global(CONSTANTS), ty);
        let whole = if is_one {
            ExprKind::Address(place)
        } else {
            ExprKind::Read(place)
        };
        let start = tree.expr(whole, Ty::unsigned(64));
        let made = make(&mut tree, start);
        work_out(&mut tree, made);
        let found = Mentions::of(&tree, CODE, &ground(b"")).globals;
        assert!(
            found
                .iter()
                .all(|one| (one.address, one.size) == (CONSTANTS, size))
        );
        found.iter().map(|one| one.holds).collect()
    }

    /// Have a function do nothing but work something out.
    fn work_out(tree: &mut Tree, value: ExprId) {
        let value = tree.stmt(StmtKind::Expr(value));
        let body = tree.block();
        tree[body].push(value);
        tree.body = Some(body);
    }

    /// Make an address that of something else.
    fn cast(tree: &mut Tree, address: ExprId, to: Ty) -> ExprId {
        let ty = tree.types.pointer(to);
        tree.expr(ExprKind::Cast(address), ty)
    }

    #[test]
    fn what_a_function_takes_is_mentioned_with_all_that_is_in_it() {
        let mut tree = Tree::default();
        let starts = [CODE + 0x800, CODE + 0x900];
        let [other, _] = starts.map(|start| tree.new_layout((start, 1), Vec::new(), None));
        let part = Part {
            place: 0,
            width: 8,
            name: PartName::Place,
            ty: tree.types.pointer(other),
        };
        let taken = tree.new_layout((CODE, 1), vec![part], None);
        let ty = tree.types.pointer(taken);
        let param = tree.declare(VarName::Param(1), ty);
        tree.params.push(param);
        // No expression has one of them, and nobody leads to the last.
        let found = Mentions::of(&tree, CODE, &ground(b"")).types;
        assert_eq!(*found, ["s_00001000_1".into(), "s_00001800_1".into()]);
    }

    #[test]
    fn a_structure_is_mentioned_where_it_is_given_or_used() {
        let mut tree = Tree::default();
        let starts = [CODE, CODE + 0x800, CODE + 0x900];
        let [given, used, _] = starts.map(|start| {
            let made = tree.new_layout((start, 1), Vec::new(), None);
            tree.types.pointer(made)
        });
        tree.gives = given;
        let none = tree.expr(ExprKind::Const(0), used);
        work_out(&mut tree, none);
        let found = Mentions::of(&tree, CODE, &ground(b"")).types;
        assert_eq!(*found, ["s_00001000_1".into(), "s_00001800_1".into()]);
    }

    #[test]
    fn a_type_that_every_file_has_is_not_mentioned() {
        let mut tree = Tree::default();
        for name in ["uint64_t", "int32_t", "uint256_t", "code", "int", "size_t"] {
            let name = tree.texts.add(name);
            tree.types.add(Type::Named(name, Ty::unsigned(64)));
        }
        let found = Mentions::of(&tree, CODE, &ground(b"")).types;
        assert_eq!(*found, ["size_t".into()]);
    }

    #[test]
    fn the_use_of_an_address_says_what_is_there() {
        let word = Ty::unsigned(32);
        let taken = |size, to| held(size, |tree, start| cast(tree, start, to));
        assert_eq!(taken(12, word), [None, Some(word)]);
        assert_eq!(taken(8, Ty::real(64)), [None, Some(Ty::real(64))]);
        // Nobody writes a number of a type without one, or of such a width.
        for to in [Ty::CODE, Ty::VOID, Ty::BOOL, Ty::real(80)] {
            assert_eq!(taken(12, to), [None], "{to:?}");
        }
    }

    #[test]
    fn an_address_is_counted_from_what_is_there() {
        let word = Ty::unsigned(32);
        let counted = |operator, at: usize| {
            held(12, |tree, start| {
                let past = tree.expr(ExprKind::Const(4), Ty::unsigned(64));
                let number = tree.expr(ExprKind::Implied(start), Ty::unsigned(64));
                let mut both = [past; 2];
                both[at] = number;
                let sum = ExprKind::Binary(operator, both[0], both[1]);
                let sum = tree.expr(sum, Ty::unsigned(64));
                cast(tree, sum, word)
            })
        };
        assert_eq!(counted(Operator::Add, 0), [None, Some(word)]);
        assert_eq!(counted(Operator::Add, 1), [None, Some(word)]);
        assert_eq!(counted(Operator::Mul, 0), [None]);
    }

    #[test]
    fn what_a_number_holds_is_not_where_it_is() {
        let held = held(8, |tree, start| {
            let ExprKind::Address(place) = tree[start].kind else {
                unreachable!()
            };
            let number = tree.expr(ExprKind::Read(place), Ty::unsigned(64));
            cast(tree, number, Ty::BYTE)
        });
        assert_eq!(held, [None]);
    }
}
