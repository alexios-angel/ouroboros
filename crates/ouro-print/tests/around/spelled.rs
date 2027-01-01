//! What a function takes and gives, as the tests write it: one text, in which a
//! type is a letter, the number or the name that belongs to it, and then the
//! types it is made of. What the function gives comes first.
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

use logos::{Lexer, Logos};
use ouro_tree::{Layout, Part, PartName, Prototype, Tree, Ty, Type, VarName};

/// What a function takes and gives. None where the text says none of these.
pub fn prototype(text: &str) -> Option<Prototype> {
    let (mut tree, mut pieces) = (Tree::default(), Piece::lexer(text));
    tree.gives = read(&mut pieces, &mut tree)?;
    while !pieces.remainder().is_empty() {
        let ty = read(&mut pieces, &mut tree)?;
        let number = tree.params.len() as u32 + 1;
        let param = tree.declare(VarName::Param(number), ty);
        tree.params.push(param);
    }
    Some(Prototype::of(&tree))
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
        Piece::Void => return Some(Ty::VOID),
        Piece::Signed(bits) => return Some(Ty::int(bits, true)),
        Piece::Unsigned(bits) => return Some(Ty::unsigned(bits)),
        Piece::Real(bits) => return Some(Ty::real(bits)),
        Piece::Pointer => Type::Pointer(read(pieces, tree)?),
        Piece::Array(count) => Type::Array(read(pieces, tree)?, count),
        Piece::Struct(name) => {
            let name = tree.texts.add(name);
            if pieces.remainder().starts_with('{') {
                let parts = parts(pieces, tree)?;
                let size = None;
                tree.layouts.push(Layout { name, parts, size });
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

/// Read what is in a structure.
fn parts<'a>(pieces: &mut Lexer<'a, Piece<'a>>, tree: &mut Tree) -> Option<Vec<Part>> {
    let Piece::Layout(count) = pieces.next()?.ok()? else {
        return None;
    };
    let mut part = || {
        let Piece::Part((place, width)) = pieces.next()?.ok()? else {
            return None;
        };
        let ty = read(pieces, tree)?;
        Some(Part {
            place,
            width,
            name: PartName::of(&tree.types, place, ty),
            ty,
        })
    };
    (0..count).map(|_| part()).collect()
}
