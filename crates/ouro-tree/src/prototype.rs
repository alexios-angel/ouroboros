//! What a function takes and gives, kept apart from its tree.
//!
//! Whoever calls a function writes the arguments by this, and the function's
//! own tree is gone by then. A program has hundreds of thousands of functions,
//! so this is small: one text, in which a type is a letter, the number or the
//! name that belongs to it, and then the types it is made of. What the
//! function gives comes first, and after it what it takes.
//!
//! | Written        | The type                                             |
//! |----------------|------------------------------------------------------|
//! | `v`            | nothing                                              |
//! | `i32`, `u8`    | a whole number with a sign, and one without          |
//! | `f64`          | a floating-point number                              |
//! | `*u8`          | the address of a byte                                |
//! | `[16u8`        | 16 bytes, one after another                          |
//! | `(2v*u8u64`    | a function that gives nothing and takes two things   |
//! | `s4:stat`      | a structure whose name has 4 letters                 |
//! | `s1:a{1+8,4u32`| the same with what is in it: one thing, 8 bytes on, |
//! |                | which has 4 bytes                                   |
//! | `n6:size_tu64` | a type by a name of its own                          |

use std::fmt::Write as _;
use std::iter;

use logos::{Lexer, Logos};
use serde::{Deserialize, Serialize};

use crate::declared::Declared;
use crate::layouts::{Layout, Part};
use crate::text::Text;
use crate::tree::Tree;
use crate::ty::{Ty, Type};

/// No structure is told any more after so many letters. Each call reads all of
/// it, and one structure may lead to thousands of others.
const LONGEST: usize = 1 << 12;

/// What a function takes and gives.
#[derive(Clone, PartialEq, Eq, Hash, Debug, Serialize, Deserialize)]
pub struct Prototype(Box<str>);

impl Prototype {
    /// What the function that a tree is takes and gives.
    #[must_use]
    pub fn of(tree: &Tree) -> Self {
        let mut text = String::new();
        let takes = tree.params.iter().map(|param| tree[*param].ty);
        for ty in iter::once(tree.gives).chain(takes) {
            write(tree, ty, &mut text);
        }
        Self(text.into())
    }

    /// The same in the types of another tree. None where the text is none that
    /// [`Self::of`] wrote.
    pub(crate) fn put_into(&self, tree: &mut Tree) -> Option<Declared> {
        let mut pieces = Piece::lexer(&self.0);
        let gives = read(&mut pieces, tree)?;
        let mut found = Declared::giving(gives);
        while !pieces.remainder().is_empty() {
            found.takes.push(read(&mut pieces, tree)?);
        }
        Some(found)
    }
}

/// What the text of a type begins with.
#[derive(Logos)]
enum Piece<'a> {
    #[token("v")]
    Void,
    #[regex("i[0-9]+", number)]
    Signed(u32),
    #[regex("u[0-9]+", number)]
    Unsigned(u32),
    #[regex("f[0-9]+", number)]
    Real(u32),
    #[token("*")]
    Pointer,
    #[regex(r"\[[0-9]+", number)]
    Array(u64),
    #[regex(r"\([0-9]+", number)]
    Function(u32),
    #[regex("s[0-9]+:", name)]
    Struct(&'a str),
    #[regex("n[0-9]+:", name)]
    Named(&'a str),
    #[regex(r"\{[0-9]+", number)]
    Layout(u32),
    #[regex(r"\+[0-9]+,[0-9]+", numbers)]
    Part((u32, u32)),
}

fn number<'a, T: std::str::FromStr>(piece: &mut Lexer<'a, Piece<'a>>) -> Option<T> {
    piece.slice()[1..].parse().ok()
}

fn numbers<'a>(piece: &mut Lexer<'a, Piece<'a>>) -> Option<(u32, u32)> {
    let (place, width) = piece.slice()[1..].split_once(',')?;
    Some((place.parse().ok()?, width.parse().ok()?))
}

/// The name after a piece, which says how many bytes it has.
fn name<'a>(piece: &mut Lexer<'a, Piece<'a>>) -> Option<&'a str> {
    let count = piece.slice()[1..].trim_end_matches(':').parse().ok()?;
    let name = piece.remainder().get(..count)?;
    piece.bump(count);
    Some(name)
}

fn read<'a>(pieces: &mut Lexer<'a, Piece<'a>>, tree: &mut Tree) -> Option<Ty> {
    let found = match pieces.next()?.ok()? {
        Piece::Void => Type::Void,
        Piece::Signed(bits) => Type::Int { bits, signed: true },
        Piece::Unsigned(bits) => Type::Int {
            bits,
            signed: false,
        },
        Piece::Real(bits) => Type::Real(bits),
        Piece::Pointer => Type::Pointer(read(pieces, tree)?),
        Piece::Array(count) => Type::Array(read(pieces, tree)?, count),
        Piece::Struct(name) => {
            let name = tree.texts.add(name);
            if pieces.remainder().starts_with('{') {
                read_layout(pieces, tree, name)?;
            }
            Type::Struct(name)
        }
        Piece::Named(name) => {
            let name = tree.texts.add(name);
            Type::Named(name, read(pieces, tree)?)
        }
        Piece::Function(count) => {
            let gives = read(pieces, tree)?;
            let takes: Option<Vec<_>> = (0..count).map(|_| read(pieces, tree)).collect();
            return Some(tree.types.function(gives, &takes?));
        }
        Piece::Layout(_) | Piece::Part(_) => return None,
    };
    Some(tree.types.add(found))
}

/// Read what is in a structure, and add it to a tree.
fn read_layout<'a>(pieces: &mut Lexer<'a, Piece<'a>>, tree: &mut Tree, name: Text) -> Option<()> {
    let Piece::Layout(count) = pieces.next()?.ok()? else {
        return None;
    };
    let mut parts = Vec::new();
    for _ in 0..count {
        let Piece::Part((place, width)) = pieces.next()?.ok()? else {
            return None;
        };
        let ty = read(pieces, tree)?;
        let name = tree.part_name(place, ty);
        parts.push(Part {
            place,
            width,
            name,
            ty,
        });
    }
    tree.add_layout(Layout {
        name,
        parts,
        size: None,
    });
    Some(())
}

fn write(tree: &Tree, ty: Ty, out: &mut String) {
    let (types, texts) = (&tree.types, &tree.texts);
    // Writing to a string never fails.
    let _ = match types.get(ty) {
        Type::Void => write!(out, "v"),
        Type::Int { bits, signed: true } => write!(out, "i{bits}"),
        Type::Int { bits, .. } => write!(out, "u{bits}"),
        Type::Real(bits) => write!(out, "f{bits}"),
        Type::Pointer(_) => write!(out, "*"),
        Type::Array(_, count) => write!(out, "[{count}"),
        Type::Function(_, takes) => write!(out, "({}", types.list(takes).len()),
        Type::Struct(name) => write!(out, "s{}:{}", texts.get(name).len(), texts.get(name)),
        Type::Named(name, _) => write!(out, "n{}:{}", texts.get(name).len(), texts.get(name)),
    };
    match types.get(ty) {
        Type::Pointer(under) | Type::Array(under, _) | Type::Named(_, under) => {
            write(tree, under, out);
        }
        Type::Function(gives, takes) => {
            for ty in iter::once(&gives).chain(types.list(takes)) {
                write(tree, *ty, out);
            }
        }
        Type::Struct(name) => write_layout(tree, ty, texts.get(name), out),
        _ => {}
    }
}

/// Write what is in a structure after its name, where that is known. It is
/// written once: a structure may well hold the address of another one like it.
fn write_layout(tree: &Tree, ty: Ty, name: &str, out: &mut String) {
    let is_told = out.len() < LONGEST && !out.contains(&format!("{name}{{"));
    let Some(layout) = tree.layout(ty).filter(|_| is_told) else {
        return;
    };
    let _ = write!(out, "{{{}", layout.parts.len());
    for part in &layout.parts {
        let _ = write!(out, "+{},{}", part.place, part.width);
        write(tree, part.ty, out);
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::tree::VarName;

    /// A function that gives the first of these and takes the others.
    fn function(tree: &mut Tree, types: &[Ty]) -> Prototype {
        tree.gives = types[0];
        for (index, ty) in types[1..].iter().enumerate() {
            let param = tree.declare(VarName::Param(index as u32 + 1), *ty);
            tree.params.push(param);
        }
        Prototype::of(tree)
    }

    #[test]
    fn a_function_of_numbers_is_a_few_letters() {
        let made = function(
            &mut Tree::default(),
            &[Ty::int(32, true), Ty::BYTE, Ty::real(64)],
        );
        assert_eq!(&*made.0, "i32u8f64");
        assert_eq!(size_of::<Prototype>(), 16);
    }

    #[test]
    fn a_type_goes_from_one_tree_to_another() {
        let mut tree = Tree::default();
        let (size, status) = (tree.texts.add("size_t"), tree.texts.add("st\u{e4}t"));
        let size = tree.types.add(Type::Named(size, Ty::unsigned(64)));
        let status = tree.types.add(Type::Struct(status));
        let bytes = tree.types.add(Type::Array(Ty::BYTE, 16));
        let called = tree.types.function(Ty::VOID, &[size, bytes]);
        let (called, status) = (tree.types.pointer(called), tree.types.pointer(status));
        let made = function(&mut tree, &[Ty::VOID, called, status, Ty::CODE, Ty::INT]);
        let text = "v*(2vn6:size_tu64[16u8*s5:st\u{e4}t*n4:codevn3:inti32";
        assert_eq!(&*made.0, text);

        let mut other = Tree::default();
        other.texts.add("another");
        other.types.add(Type::Pointer(Ty::BYTE));
        let found = made.put_into(&mut other).unwrap();
        assert_eq!(found.takes[2..], [Ty::CODE, Ty::INT]);
        let types: Vec<_> = iter::once(found.gives).chain(found.takes).collect();
        assert_eq!(function(&mut other, &types), made);
    }

    /// A tree that knows one structure: it holds the address of another one like
    /// it, and a number. Gives the type of its address, too.
    fn with_a_list() -> (Tree, Ty) {
        let mut tree = Tree::default();
        let name = tree.texts.add("node");
        let node = tree.types.add(Type::Struct(name));
        let next = tree.types.pointer(node);
        let parts = [(0, 8, next), (12, 4, Ty::real(32))].map(|(place, width, ty)| Part {
            place,
            width,
            name: tree.part_name(place, ty),
            ty,
        });
        let parts = parts.to_vec();
        tree.add_layout(Layout {
            name,
            parts,
            size: None,
        });
        (tree, next)
    }

    #[test]
    fn what_is_in_a_structure_goes_with_it() {
        let (mut tree, next) = with_a_list();
        let made = function(&mut tree, &[Ty::VOID, next, next]);
        assert_eq!(&*made.0, "v*s4:node{2+0,8*s4:node+12,4f32*s4:node");

        let mut other = Tree::default();
        let found = made.put_into(&mut other).unwrap();
        let node = other.types.pointee(found.takes[0]).unwrap();
        let parts = other.layout(node).unwrap().parts.iter();
        let names: Vec<_> = parts.map(|part| other.texts.get(part.name)).collect();
        assert_eq!(names, ["field_0", "field_c"]);
        let types: Vec<_> = iter::once(found.gives).chain(found.takes).collect();
        assert_eq!(function(&mut other, &types), made);
        // What a tree knows of a structure stays as it is.
        made.put_into(&mut other).unwrap();
        assert_eq!(other.layouts.len(), 1);
    }

    #[test]
    fn what_a_structure_leads_to_has_an_end() {
        let mut tree = Tree::default();
        let mut next = Ty::BYTE;
        for number in 0..10_000 {
            let name = tree.texts.format(format_args!("s_{number}"));
            let part = Part {
                place: 8,
                width: 8,
                name: tree.part_name(8, next),
                ty: next,
            };
            let parts = vec![part];
            tree.layouts.push(Layout {
                name,
                parts,
                size: None,
            });
            let made = tree.types.add(Type::Struct(name));
            next = tree.types.pointer(made);
        }
        let made = function(&mut tree, &[Ty::VOID, next]);
        assert!(made.0.len() < LONGEST + 100, "{}", made.0.len());
        assert!(made.put_into(&mut Tree::default()).is_some());
    }

    #[test]
    fn what_nobody_wrote_is_no_function() {
        let texts = ["", "x", "i", "*", "i32*", "s9:stat", "(2vv", "i99999999999"];
        let broken = [
            "s1:a{",
            "s1:a{1",
            "s1:a{1v",
            "s1:a{1+0,4",
            "s1:a{1+0u8",
            "{0",
            "+0,4v",
        ];
        for text in texts.into_iter().chain(broken) {
            let made = Prototype(text.into()).put_into(&mut Tree::default());
            assert!(made.is_none(), "{text}");
        }
    }
}
