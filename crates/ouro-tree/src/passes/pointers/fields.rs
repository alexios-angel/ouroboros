//! What has several things at places of their own is a structure, and each of
//! them a field.

use smallvec::SmallVec;

use super::{CAST, Pointers, Use, Way};
use crate::layouts::Part;
use crate::tree::{Expr, ExprKind};
use crate::ty::Ty;
use crate::uses::Above;

/// No field is further into a structure than this.
// ponytail: what is further on is the rest of a large object more often than
// a table at an address of its own. The map of memory would tell the two apart.
const FURTHEST: i64 = 1 << 20;

/// Something that is read or written at a place, and how often.
#[derive(Clone, Copy)]
pub(super) struct Seen {
    pub place: u32,
    pub width: u32,
    ty: Ty,
    count: usize,
}

impl Seen {
    /// Whether two of them share a byte.
    const fn meets(&self, other: &Self) -> bool {
        self.place < other.place + other.width && other.place < self.place + self.width
    }
}

/// Which structure a variable is the address of.
impl Pointers<'_> {
    /// Make a structure of what most uses of a variable reach at places of its
    /// own, where more casts go with that than so many. None for a single
    /// thing.
    pub(super) fn own_structure(&mut self, uses: &[Use], least: i32) -> Option<Ty> {
        let parts = self.parts_of(uses);
        // As long as it has no name, no function takes its address.
        if parts.len() < 2 || self.saved_in(uses, Ty::VOID, &parts) <= least {
            return None;
        }
        Some(self.edit.tree.new_layout(self.entry, parts, None))
    }

    /// What is at the places that uses of a variable reach: the things that most
    /// of them do, as far as no two share a byte.
    pub(super) fn parts_of(&mut self, uses: &[Use]) -> Vec<Part> {
        let mut seen: SmallVec<[Seen; 8]> = SmallVec::new();
        for used in uses {
            let Some(new) = self.seen_by(used) else {
                continue;
            };
            let same = |known: &&mut Seen| (known.place, known.ty) == (new.place, new.ty);
            match seen.iter_mut().find(same) {
                Some(known) => known.count += 1,
                None => seen.push(new),
            }
        }
        // What is wider than an address is a copy of several things more often
        // than one.
        seen.sort_by_key(|one| (one.width > 8, std::cmp::Reverse(one.count)));
        let mut taken: SmallVec<[Seen; 8]> = SmallVec::new();
        for one in seen {
            if !taken.iter().any(|other| other.meets(&one)) {
                taken.push(one);
            }
        }
        taken.sort_unstable_by_key(|one| one.place);
        let tree = &mut *self.edit.tree;
        let parts = taken.iter().map(|one| Part {
            place: one.place,
            width: one.width,
            name: tree.field_name(one.place),
            ty: one.ty,
        });
        parts.collect()
    }

    /// The one thing that a use reads or writes at a place that is known.
    pub(super) fn seen_by(&self, used: &Use) -> Option<Seen> {
        let Way::Reached(ty) = used.way else {
            return None;
        };
        let place = used.offset.filter(|place| (0..FURTHEST).contains(place))?;
        let Above::Expr(cast) = self.edit.uses.above(used.value) else {
            return None;
        };
        let Above::Expr(there) = self.edit.uses.above(cast) else {
            return None;
        };
        let is_one = matches!(self.edit.tree[there].kind, ExprKind::Deref(_));
        Some(Seen {
            place: place as u32,
            width: self.width_of(ty).filter(|_| is_one)?,
            ty,
            count: 1,
        })
    }

    /// How many bytes a field of a type has. None for what is written as a wider
    /// type, or may not be a field.
    fn width_of(&self, ty: Ty) -> Option<u32> {
        let bare = self.edit.tree.types.bare(ty);
        let is_whole = matches!(bare.whole(), Some((8 | 16 | 32 | 64 | 128 | 256 | 512, _)));
        let is_real = matches!(bare.real_bits(), Some(32 | 64));
        bare.bytes().filter(|_| is_whole || is_real)
    }

    /// How many casts fewer there are, each counted as [`CAST`], where a variable
    /// is the address of a structure.
    pub(super) fn saved_in(&self, uses: &[Use], structure: Ty, parts: &[Part]) -> i32 {
        let each = uses.iter().map(|used| {
            let is_start = used.step == 0;
            let part = used.offset.and_then(|offset| Part::at(parts, offset));
            match (used.way, part) {
                (Way::Worked | Way::Passed, _) => -CAST,
                (Way::Reached(there), Some(part)) => self.reaches(part.ty, there),
                (Way::Taken(there), _) if is_start && self.goes_for(structure, there) => CAST,
                (Way::Taken(there), Some(part)) if self.goes_for(part.ty, there) => CAST,
                (_, None) if !is_start => -CAST,
                _ => 0,
            }
        });
        each.sum()
    }
}

/// How the uses of such a variable are written.
impl Pointers<'_> {
    /// The field that a use of the address of a structure is of. None where it is
    /// the address itself that goes on, or a number.
    pub(super) fn field_for(&self, used: &Use, structure: Ty) -> Option<Part> {
        let part = Part::at(&self.edit.tree.layout(structure)?.parts, used.offset?)?;
        let is_field = match used.way {
            Way::Worked => false,
            _ if used.step != 0 => true,
            Way::Reached(there) => self.is_as_wide(part.ty, there),
            Way::Taken(there) => !self.goes_for(structure, there) && self.goes_for(part.ty, there),
            Way::Handed | Way::Passed => false,
        };
        is_field.then_some(part)
    }

    /// Have an address be that of a field: `&p->f`, or `&x.f`.
    pub(super) fn point_at(&mut self, used: &Use, structure: Ty, part: Part) {
        let tree = &mut *self.edit.tree;
        let mut start = used.read;
        if used.value == used.read {
            // What was the address itself is that of the field from here on.
            let Expr { kind, ty } = tree[used.read];
            start = tree.expr(kind, ty);
        }
        let whole = match tree[start].kind {
            ExprKind::Address(object) => object,
            _ => tree.expr(ExprKind::Deref(start), structure),
        };
        let field = tree.expr(ExprKind::Member(whole, part.name), part.ty);
        let ty = tree.types.pointer(part.ty);
        tree[used.value] = Expr {
            kind: ExprKind::Address(field),
            ty,
        };
        for expr in [start, whole, field, used.value] {
            self.edit.hold_parts(expr);
        }
    }
}
