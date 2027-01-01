//! What is in the structures that the types of a tree name.

use serde::{Deserialize, Serialize};

use crate::text::Text;
use crate::tree::{ExprId, ExprKind, Tree};
use crate::ty::{Ty, Type};

/// What is in a structure, as far as a function has to know.
#[derive(Clone, PartialEq, Eq, Debug, Serialize, Deserialize)]
pub struct Layout {
    /// What the structure is called.
    pub name: Text,
    /// What is in it, by place. No two share a byte.
    pub parts: Vec<Part>,
}

/// One thing in a structure.
#[derive(Clone, Copy, PartialEq, Eq, Debug, Serialize, Deserialize)]
pub struct Part {
    /// How many bytes from the start it is.
    pub place: u32,
    /// How many bytes it has.
    pub width: u32,
    /// What it is called.
    pub name: Text,
    /// What it holds.
    pub ty: Ty,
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

    /// The field that a place `p->f` or `x.f` is, where it is known what else is
    /// in that structure.
    #[must_use]
    pub fn part_of(&self, member: ExprId) -> Option<Part> {
        let ExprKind::Member(whole, name) = self[member].kind else {
            return None;
        };
        let parts = self.layout(self[whole].ty)?.parts.iter();
        parts.copied().find(|part| part.name == name)
    }

    /// Add what is in a structure, if that is not known.
    pub(crate) fn add_layout(&mut self, layout: Layout) {
        let mut known = self.layouts.iter();
        if known.all(|known| known.name != layout.name) {
            self.layouts.push(layout);
        }
    }

    /// The name of what is so many bytes from the start of a structure, where
    /// nobody knows another.
    pub(crate) fn field_name(&mut self, place: u32) -> Text {
        self.texts.format(format_args!("field_{place:x}"))
    }
}
