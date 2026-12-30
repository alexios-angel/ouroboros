//! What the C of a function mentions that stands outside of it.

use ouro_print::{Language, fitting, write_type};
use ouro_tree::{Around, Callee, ExprKind, Text, Tree, Ty, Type};

use crate::ground::Ground;

/// What a function mentions, each thing once and in order.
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
    /// What a tree mentions.
    pub fn of(tree: &Tree, ground: &Ground<'_>) -> Self {
        let mut found = Found::default();
        for expr in tree.all_exprs() {
            let ty = tree[expr].ty;
            match tree[expr].kind {
                ExprKind::Function(address) => found.function(address, ground),
                ExprKind::Global(address) => found.globals.push(Global {
                    address,
                    size: size_of(tree, ty),
                }),
                ExprKind::Call(call) => match tree[call].callee {
                    Callee::Function(address) => found.function(address, ground),
                    Callee::Named(name) => found.named(tree, name, ty),
                    Callee::Value(_) => {}
                },
                _ => {}
            }
        }
        found.sorted(tree, ground)
    }
}

#[derive(Default)]
struct Found {
    /// Where the functions start.
    functions: Vec<u64>,
    globals: Vec<Global>,
    outside: Vec<Outside>,
}

impl Found {
    /// The function at an address. One that only leads to a library is no part
    /// of the program's source, and goes by the name of the library's.
    fn function(&mut self, address: u64, ground: &Ground<'_>) {
        match Around::library(ground, address) {
            Some(name) => self.outside.push(Outside {
                name: fitting(name, Language::C).into(),
                bits: 0,
                gives: "uint64_t".into(),
            }),
            None => self.functions.push(address),
        }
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

    fn sorted(mut self, tree: &Tree, ground: &Ground<'_>) -> Mentions {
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
            types: types_of(tree),
        }
    }
}

/// The names of its own that a tree has for types.
fn types_of(tree: &Tree) -> Box<[Box<str>]> {
    let names = tree.types.names().map(|name| tree.texts.get(name));
    // C itself has these, or `ouro.h`.
    let names = names.filter(|name| !["code", "int"].contains(name));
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
