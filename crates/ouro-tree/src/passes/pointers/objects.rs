//! An object of the function's own that has several things at places of their
//! own is a structure, and each of them a field: `x.field_8`.
//!
//! It stays as large as it is, as others may know it by its address.

use super::{CAST, Pointers, Use, Way};
use crate::layouts::Part;
use crate::tree::{Expr, ExprKind, VarId};
use crate::ty::{Ty, Type};

impl Pointers<'_> {
    /// Make a structure of so many bytes of what most uses of an object reach,
    /// where more casts go with that than so many.
    pub(super) fn object(&mut self, uses: &[Use], least: i32, count: u64) -> Option<Ty> {
        let size = u32::try_from(count).ok()?;
        let of_fields = uses.iter().filter(|used| self.may_be_field(used, size));
        let of_fields: Vec<Use> = of_fields.copied().collect();
        let mut parts = self.parts_of(&of_fields);
        let is_better = self.saved_in_object(uses, &parts) > least;
        is_better.then(|| {
            // An array stays one where some of its elements are read in part.
            self.add_nested(of_fields, &mut parts);
            self.made(uses[0].var, parts, Some(size))
        })
    }

    /// Whether what a use reaches may be a field of an object of so many bytes.
    /// What is past its end is a part of something else. And no compiler puts a
    /// number where none of its width belongs: that is several things, or a part
    /// of one.
    fn may_be_field(&self, used: &Use, size: u32) -> bool {
        self.seen_by(used).is_some_and(|seen| {
            seen.place + seen.width <= size && seen.place.is_multiple_of(seen.width)
        })
    }

    /// How many casts fewer there are, each counted as [`CAST`], where an array
    /// of bytes is a structure. What is at no part of that has its cast already.
    fn saved_in_object(&self, uses: &[Use], parts: &[Part]) -> i32 {
        let each = uses.iter().map(|used| {
            let part = used.offset.and_then(|offset| Part::at(parts, offset));
            match (used.way, part) {
                (Way::Reached(there), Some(part)) => self.reaches(part.ty, there),
                (Way::Taken(there), _) if used.step == 0 && there == Ty::VOID => CAST,
                (Way::Taken(there), Some(part)) if self.goes_for(part.ty, there) => CAST,
                _ => 0,
            }
        });
        each.sum()
    }

    /// Whether a variable is an array of bytes, and not an address.
    pub(super) fn is_object(&self, var: VarId) -> bool {
        matches!(self.edit.tree.types.get(self.held(var)), Type::Array(..))
    }

    /// Have an array of bytes be a structure, and each read of it, which gives
    /// where it is, take its address.
    pub(super) fn change_object(&mut self, var: VarId, to: Ty) {
        let ty = self.edit.tree.types.pointer(to);
        self.edit.tree[var].ty = to;
        for at in 0..self.edit.uses.of_var(var).len() {
            let place = self.edit.uses.of_var(var)[at];
            self.edit.tree[place].ty = to;
            if let Some(read) = self.edit.read_of(place) {
                let kind = ExprKind::Address(place);
                self.edit.tree[read] = Expr { kind, ty };
            }
        }
        self.edit.uses.take_address(var);
    }
}
