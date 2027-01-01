//! What a function takes and gives, kept apart from its tree.
//!
//! Whoever calls a function writes the arguments by this, and the function's
//! own tree is gone by then. A program has hundreds of thousands of functions,
//! so this is small: a few bytes that say what each type is, and after that the
//! types it is made of. What the function gives comes first, and after it what
//! it takes.

use std::iter;

use serde::{Deserialize, Serialize};

use crate::declared::Declared;
use crate::layouts::{Layout, Part, PartName};
use crate::text::Text;
use crate::tree::Tree;
use crate::ty::{Ty, Type};

/// No structure is told any more after so many bytes. Each call reads all of
/// it, and one structure may lead to thousands of others.
const LONGEST: usize = 1 << 12;

/// What a function takes and gives.
#[derive(Clone, PartialEq, Eq, Hash, Debug)]
pub struct Prototype(Box<[u8]>);

impl Prototype {
    /// What the function that a tree is takes and gives.
    #[must_use]
    pub fn of(tree: &Tree) -> Self {
        let mut writer = Writer {
            tree,
            out: Vec::new(),
            told: Vec::new(),
        };
        let takes = tree.params.iter().map(|param| tree[*param].ty);
        for ty in iter::once(tree.gives).chain(takes) {
            writer.ty(ty);
        }
        Self(writer.out.into())
    }

    /// The same in the types of another tree. None where these are no bytes that
    /// [`Self::of`] wrote.
    pub(crate) fn put_into(&self, tree: &mut Tree) -> Option<Declared> {
        let mut reader = Reader {
            left: &self.0,
            tree,
        };
        let mut found = Declared::giving(reader.ty()?);
        while !reader.left.is_empty() {
            found.takes.push(reader.ty()?);
        }
        Some(found)
    }
}

/// What a type is, but for the types it is made of: those come after it.
#[derive(Clone, Copy, PartialEq, Eq, Debug, Serialize, Deserialize)]
enum Piece<'a> {
    /// A number, or nothing.
    Plain(Ty),
    Pointer,
    /// So many of one type.
    Array(u64),
    /// A function that takes so many things. What it gives comes first.
    Function(u32),
    /// A structure of this name.
    Struct(&'a str),
    /// The same with so many parts, which come after it.
    Told(&'a str, u32),
    /// What is so many bytes from the start of a structure, and how many it has.
    Part(u32, u32),
    /// A type by a name of its own.
    Named(&'a str),
}

struct Writer<'t> {
    tree: &'t Tree,
    out: Vec<u8>,
    /// The structures that were told.
    told: Vec<Text>,
}

impl<'t> Writer<'t> {
    fn put(&mut self, piece: Piece<'_>) {
        let out = std::mem::take(&mut self.out);
        self.out = postcard::to_extend(&piece, out).expect("a list takes all");
    }

    fn ty(&mut self, ty: Ty) {
        let Tree { types, texts, .. } = self.tree;
        match types.get(ty) {
            Type::Void | Type::Int { .. } | Type::Real(_) => self.put(Piece::Plain(ty)),
            Type::Pointer(under) => {
                self.put(Piece::Pointer);
                self.ty(under);
            }
            Type::Array(under, count) => {
                self.put(Piece::Array(count));
                self.ty(under);
            }
            Type::Named(name, under) => {
                self.put(Piece::Named(texts.get(name)));
                self.ty(under);
            }
            Type::Function(gives, takes) => {
                let takes = types.list(takes);
                self.put(Piece::Function(takes.len() as u32));
                for ty in iter::once(&gives).chain(takes) {
                    self.ty(*ty);
                }
            }
            Type::Struct(name) => match self.untold(ty, name) {
                Some(layout) => self.layout(texts.get(name), layout),
                None => self.put(Piece::Struct(texts.get(name))),
            },
        }
    }

    /// What is in a structure, where that is known and is to be told here. It is
    /// told once: a structure may well hold the address of another one like it.
    fn untold(&mut self, ty: Ty, name: Text) -> Option<&'t Layout> {
        let is_told = self.out.len() >= LONGEST || self.told.contains(&name);
        let layout = self.tree.layout(ty).filter(|_| !is_told)?;
        self.told.push(name);
        Some(layout)
    }

    fn layout(&mut self, name: &str, layout: &Layout) {
        self.put(Piece::Told(name, layout.parts.len() as u32));
        for part in &layout.parts {
            self.put(Piece::Part(part.place, part.width));
            self.ty(part.ty);
        }
    }
}

struct Reader<'a, 't> {
    left: &'a [u8],
    tree: &'t mut Tree,
}

impl<'a> Reader<'a, '_> {
    fn next(&mut self) -> Option<Piece<'a>> {
        let (piece, left) = postcard::take_from_bytes(self.left).ok()?;
        self.left = left;
        Some(piece)
    }

    fn ty(&mut self) -> Option<Ty> {
        let found = match self.next()? {
            Piece::Plain(ty) => return ty.is_plain().then_some(ty),
            Piece::Pointer => Type::Pointer(self.ty()?),
            Piece::Array(count) => Type::Array(self.ty()?, count),
            Piece::Function(count) => {
                let gives = self.ty()?;
                let takes: Option<Vec<_>> = (0..count).map(|_| self.ty()).collect();
                return Some(self.tree.types.function(gives, &takes?));
            }
            Piece::Struct(name) => Type::Struct(self.tree.texts.add(name)),
            Piece::Told(name, count) => {
                let name = self.tree.texts.add(name);
                let parts: Option<_> = (0..count).map(|_| self.part()).collect();
                let (parts, size) = (parts?, None);
                self.tree.add_layout(Layout { name, parts, size });
                Type::Struct(name)
            }
            Piece::Named(name) => {
                let name = self.tree.texts.add(name);
                Type::Named(name, self.ty()?)
            }
            Piece::Part(..) => return None,
        };
        Some(self.tree.types.add(found))
    }

    fn part(&mut self) -> Option<Part> {
        let Piece::Part(place, width) = self.next()? else {
            return None;
        };
        let ty = self.ty()?;
        Some(Part {
            place,
            width,
            name: PartName::of(&self.tree.types, place, ty),
            ty,
        })
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::tree::VarName;
    use Piece::{Array, Function, Named, Plain, Pointer, Struct, Told};

    /// A function that gives the first of these and takes the others.
    fn function(tree: &mut Tree, types: &[Ty]) -> Prototype {
        tree.gives = types[0];
        for (index, ty) in types[1..].iter().enumerate() {
            let param = tree.declare(VarName::Param(index as u32 + 1), *ty);
            tree.params.push(param);
        }
        Prototype::of(tree)
    }

    /// What a function takes and gives, piece by piece.
    fn pieces(made: &Prototype) -> Vec<Piece<'_>> {
        let (left, tree) = (&*made.0, &mut Tree::default());
        let mut reader = Reader { left, tree };
        iter::from_fn(|| reader.next()).collect()
    }

    #[test]
    fn a_function_of_numbers_is_a_few_bytes() {
        let types = [Ty::int(32, true), Ty::BYTE, Ty::real(64)];
        let made = function(&mut Tree::default(), &types);
        assert_eq!(pieces(&made), types.map(Piece::Plain));
        assert_eq!((made.0.len(), size_of::<Prototype>()), (8, 16));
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
        let told = [
            Plain(Ty::VOID),
            Pointer,
            Function(2),
            Plain(Ty::VOID),
            Named("size_t"),
            Plain(Ty::unsigned(64)),
            Array(16),
            Plain(Ty::BYTE),
            Pointer,
            Struct("st\u{e4}t"),
            Pointer,
            Named("code"),
            Plain(Ty::VOID),
            Named("int"),
            Plain(Ty::int(32, true)),
        ];
        assert_eq!(pieces(&made), told);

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
            name: PartName::of(&tree.types, place, ty),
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
        let told = [
            Plain(Ty::VOID),
            Pointer,
            Told("node", 2),
            Piece::Part(0, 8),
            Pointer,
            Struct("node"),
            Piece::Part(12, 4),
            Plain(Ty::real(32)),
            Pointer,
            Struct("node"),
        ];
        assert_eq!(pieces(&made), told);

        let mut other = Tree::default();
        let found = made.put_into(&mut other).unwrap();
        let node = other.types.pointee(found.takes[0]).unwrap();
        let parts = other.layout(node).unwrap().parts.iter();
        let names: Vec<_> = parts.map(Part::to_string).collect();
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
                name: PartName::of(&tree.types, 8, next),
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
        // One thing that takes two structures and has what is in the first.
        let (mut tree, next) = with_a_list();
        let called = tree.types.function(Ty::VOID, &[next, next]);
        let whole = function(&mut tree, &[called]).0;
        let cut = (0..whole.len()).map(|end| whole[..end].to_vec());
        let wrong = [
            &[Plain(Ty::BYTE), Pointer][..],
            &[Told("a", 1), Plain(Ty::VOID)],
            &[Piece::Part(0, 4), Plain(Ty::BYTE)],
            // The place of a type in one tree says nothing in another.
            &[Plain(Ty::CODE)],
        ];
        let wrong = wrong.map(|pieces| {
            let each = pieces.iter().map(postcard::to_allocvec);
            each.flat_map(Result::unwrap).collect()
        });
        let strange = [vec![99], vec![0, 255, 255, 255, 255, 255]];
        for bytes in cut.chain(wrong).chain(strange) {
            let made = Prototype(bytes.as_slice().into()).put_into(&mut Tree::default());
            assert!(made.is_none(), "{bytes:?}");
        }
    }
}
