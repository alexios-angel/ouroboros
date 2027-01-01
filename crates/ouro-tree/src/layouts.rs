//! What is in the structures that the types of a tree name.

use std::fmt;

use serde::{Deserialize, Serialize};

use crate::text::Text;
use crate::tree::{ExprId, ExprKind, Tree};
use crate::ty::{Ty, Type, Types};

/// What is in a structure, as far as a function has to know.
#[derive(Clone, PartialEq, Eq, Debug, Serialize, Deserialize)]
pub struct Layout {
    /// What the structure is called.
    pub name: Text,
    /// What is in it, by place. What lies in another thing comes after that, and
    /// no others share a byte.
    pub parts: Vec<Part>,
    /// How many bytes it has, where that is known.
    pub size: Option<u32>,
}

/// One thing in a structure. It is written as what it is called.
#[derive(Clone, Copy, PartialEq, Eq, Debug, Serialize, Deserialize)]
pub struct Part {
    /// How many bytes from the start it is.
    pub place: u32,
    /// How many bytes it has.
    pub width: u32,
    /// What it is called after.
    pub name: PartName,
    /// What it holds.
    pub ty: Ty,
}

/// What a part of a structure is called after, where nobody knows its name.
#[derive(Clone, Copy, PartialEq, Eq, Debug, Serialize, Deserialize)]
pub enum PartName {
    /// Its place: `field_8`.
    Place,
    /// Its width as well, as another one begins there: `field_8_4`.
    Width,
    /// What it is: an object with virtual functions begins with the address of
    /// theirs, its `vtable`.
    Table,
}

impl PartName {
    /// That of what is so many bytes from the start and has this type.
    #[must_use]
    pub fn of(types: &Types, place: u32, ty: Ty) -> Self {
        if place == 0 && types.pointee(ty) == Some(Ty::CODE) {
            Self::Table
        } else {
            Self::Place
        }
    }
}

impl fmt::Display for Part {
    fn fmt(&self, out: &mut fmt::Formatter<'_>) -> fmt::Result {
        let Self { place, width, .. } = self;
        match self.name {
            PartName::Place => write!(out, "field_{place:x}"),
            PartName::Width => write!(out, "field_{place:x}_{width}"),
            PartName::Table => out.write_str("vtable"),
        }
    }
}

impl Part {
    /// Where the byte after it is.
    #[must_use]
    pub const fn end(&self) -> u32 {
        self.place + self.width
    }

    /// The one of these that begins so many bytes from the start.
    pub(crate) fn at(parts: &[Self], place: i64) -> Option<Self> {
        let mut parts = parts.iter().copied();
        parts.find(|part| i64::from(part.place) == place)
    }
}

impl Tree {
    /// What is in the structure that a type is. None where nobody knows that,
    /// and for any other type.
    #[must_use]
    pub fn layout(&self, ty: Ty) -> Option<&Layout> {
        let Type::Struct(name) = self.types.get(ty) else {
            return None;
        };
        self.layouts.iter().find(|layout| layout.name == name)
    }

    /// Whether it is known what is in the structure of this name.
    #[must_use]
    pub fn has_layout(&self, name: Text) -> bool {
        self.layouts.iter().any(|layout| layout.name == name)
    }

    /// The field that a place `p->f` or `x.f` is, where it is known what else is
    /// in that structure.
    #[must_use]
    pub fn part_of(&self, member: ExprId) -> Option<Part> {
        let ExprKind::Member(whole, name) = self[member].kind else {
            return None;
        };
        let (parts, name) = (&self.layout(self[whole].ty)?.parts, self.texts.get(name));
        let mut parts = parts.iter().copied();
        parts.find(|part| part.to_string() == name)
    }

    /// The structures that the function at an address has itself.
    pub fn layouts_of(&self, entry: u64) -> impl Iterator<Item = &Layout> {
        let start = format!("s_{entry:08x}_");
        let all = self.layouts.iter();
        all.filter(move |layout| self.texts.get(layout.name).starts_with(&start))
    }

    /// The highest number of a structure that the function at an address has
    /// itself. 0 where it has none.
    pub(crate) fn last_layout(&self, entry: u64) -> u32 {
        let names = self.layouts_of(entry);
        let names = names.filter_map(|layout| self.texts.get(layout.name).rsplit('_').next());
        let numbers = names.filter_map(|number| number.parse().ok());
        numbers.max().unwrap_or(0)
    }

    /// Add a structure that the function at an address has itself, with a number
    /// that none of its others has, and of so many bytes where that is known.
    pub fn new_layout(
        &mut self,
        (entry, number): (u64, u32),
        mut parts: Vec<Part>,
        size: Option<u32>,
    ) -> Ty {
        for part in &mut parts {
            part.ty = self.without_header(part.ty);
        }
        let name = format_args!("s_{entry:08x}_{number}");
        let name = self.texts.format(name);
        self.layouts.push(Layout { name, parts, size });
        self.types.add(Type::Struct(name))
    }

    /// Forget what is in a structure.
    pub(crate) fn drop_layout(&mut self, structure: Ty) {
        if let Type::Struct(name) = self.types.get(structure) {
            self.layouts.retain(|layout| layout.name != name);
        }
    }

    /// Have a structure hold something else where it has a part of as many bytes.
    pub(crate) fn put_part(&mut self, structure: Ty, mut part: Part) {
        let Type::Struct(name) = self.types.get(structure) else {
            return;
        };
        part.ty = self.without_header(part.ty);
        let of = self.layouts.iter_mut().filter(|layout| layout.name == name);
        let mut parts = of.flat_map(|layout| &mut layout.parts);
        if let Some(known) = parts.find(|known| known.place == part.place) {
            *known = part;
        }
    }

    /// A type without the names that only a header has: `void **` for `FILE **`.
    /// Who uses a structure may never have heard of the library of a field.
    fn without_header(&mut self, ty: Ty) -> Ty {
        match self.types.get(ty) {
            Type::Pointer(to) => {
                let to = self.without_header(to);
                self.types.pointer(to)
            }
            // `ouro.h` has this one.
            Type::Named(Text::CODE, _) => ty,
            Type::Named(name, under) if !ouro_library::is_plain(self.texts.get(name)) => {
                self.without_header(under)
            }
            _ => ty,
        }
    }

    /// Add what is in a structure, if that is not known.
    pub(crate) fn add_layout(&mut self, layout: Layout) {
        let mut known = self.layouts.iter();
        if known.all(|known| known.name != layout.name) {
            self.layouts.push(layout);
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn a_structure_is_made_with_no_type_that_only_a_header_has() {
        let mut tree = Tree::default();
        let name = tree.texts.add("gzFile");
        let part = Part {
            place: 0,
            width: 8,
            name: PartName::Place,
            ty: tree.types.add(Type::Named(name, Ty::unsigned(64))),
        };
        let made = tree.new_layout((0x1000, 1), vec![part], None);
        assert_eq!(tree.layout(made).unwrap().parts[0].ty, Ty::unsigned(64));
    }
}
