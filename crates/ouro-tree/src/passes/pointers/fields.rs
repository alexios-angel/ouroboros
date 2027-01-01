//! What has several things at places of their own is a structure, and each of
//! them a field.

use std::cmp::Reverse;
use std::collections::BTreeMap;

use super::{CAST, Pointers, Use, Way};
use crate::layouts::{Part, PartName};
use crate::tree::{Expr, ExprKind, VarId};
use crate::ty::{Ty, Type};

/// No field is further into a structure than this.
// ponytail: what is further on is the rest of a large object more often than
// a table at an address of its own. The map of memory would tell the two apart.
const FURTHEST: i64 = 1 << 20;

/// Something that is read or written at a place, and how often.
#[derive(Clone, Copy)]
pub(super) struct Seen {
    pub place: u32,
    pub width: u32,
    pub ty: Ty,
    pub count: u32,
    /// How many uses were looked at before the first of it.
    first: u32,
}

impl Seen {
    /// Where the byte after it is.
    pub(super) const fn end(&self) -> u32 {
        self.place + self.width
    }

    /// The part of a structure that it is under a name.
    pub(super) const fn named(&self, name: PartName) -> Part {
        Part {
            place: self.place,
            width: self.width,
            name,
            ty: self.ty,
        }
    }
}

/// Which structure a variable is the address of.
impl Pointers<'_> {
    /// Make a structure of what most uses of a variable reach at places of its
    /// own. At least so many casts have to go with that where one of them tells
    /// what it is in. Else it has to be worth the lines that define it: one cast
    /// more goes, and half a cast for every two fields.
    pub(super) fn own_structure(&mut self, uses: &[Use], least: i32) -> Option<Ty> {
        let (var, parts) = (uses[0].var, self.parts_of(uses));
        let is_told = parts.iter().any(|part| self.tells(var, *part));
        let lines = parts.len() as i32;
        if !is_told && lines < 2 {
            return None;
        }
        // As long as it has no name, no function takes its address.
        let saved = self.saved_in(uses, Ty::VOID, &parts);
        let is_worth = if is_told {
            saved >= least.max(1)
        } else {
            saved - least >= CAST.max(lines / 2)
        };
        is_worth.then(|| self.made(var, parts, None))
    }

    /// Make a structure of these parts for a variable, and of so many bytes where
    /// that is known.
    pub(super) fn made(&mut self, var: VarId, parts: Vec<Part>, size: Option<u32>) -> Ty {
        self.numbers += 1;
        let name = (self.entry, self.numbers);
        let made = self.edit.tree.new_layout(name, parts, size);
        self.own.push((var, made));
        made
    }

    /// Whether one thing alone says what it is in: the table of an object's
    /// functions, or the address of the next one.
    fn tells(&mut self, var: VarId, part: Part) -> bool {
        let next = self.cells.within(var).get(&part.place.into()).copied();
        let is_table = self.edit.tree.types.pointee(part.ty) == Some(Ty::CODE);
        is_table && part.place == 0 || next.is_some_and(|next| self.root(next) == var)
    }

    /// All that uses of a variable reach at places that are known, the most used
    /// first.
    pub(super) fn seen_in(&self, uses: &[Use]) -> Vec<Seen> {
        let seen = uses.iter().filter_map(|used| self.seen_by(used));
        let mut seen: Vec<Seen> = seen.collect();
        for (at, one) in seen.iter_mut().enumerate() {
            one.first = at as u32;
        }
        seen.sort_unstable_by_key(|one| (one.place, one.ty, one.first));
        seen.dedup_by(|again, one| {
            let is_same = (again.place, again.ty) == (one.place, one.ty);
            one.count += u32::from(is_same);
            is_same
        });
        // What is wider than an address is a copy of several things more often
        // than one.
        seen.sort_unstable_by_key(|one| (one.width > 8, Reverse(one.count), one.first));
        seen
    }

    /// What is at the places that uses of a variable reach: the things that most
    /// of them do, as far as no two share a byte.
    pub(super) fn parts_of(&self, uses: &[Use]) -> Vec<Part> {
        let mut taken: BTreeMap<u32, Seen> = BTreeMap::new();
        for one in self.seen_in(uses) {
            // None of them share a byte, so the last one before its end is the
            // only one that may share one with it.
            let before = taken.range(..one.end()).next_back();
            if before.is_none_or(|(_, before)| before.end() <= one.place) {
                taken.insert(one.place, one);
            }
        }
        let types = &self.edit.tree.types;
        let parts = taken.values();
        let parts = parts.map(|one| one.named(PartName::of(types, one.place, one.ty)));
        parts.collect()
    }

    /// The one thing that a use reads or writes at a place that is known.
    pub(super) fn seen_by(&self, used: &Use) -> Option<Seen> {
        let Way::Reached(ty) = used.way else {
            return None;
        };
        let place = used.offset.filter(|place| (0..FURTHEST).contains(place))?;
        self.place_at(used.value)?;
        Some(Seen {
            place: place as u32,
            width: self.width_of(ty)?,
            ty,
            count: 1,
            first: 0,
        })
    }

    /// How many bytes a field of a type has. None for what is written as a wider
    /// type, or may not be a field.
    fn width_of(&self, ty: Ty) -> Option<u32> {
        let bare = self.edit.tree.types.bare(ty);
        if let Type::Pointer(_) = self.edit.tree.types.get(bare) {
            return Some(self.word / 8);
        }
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

/// What is kept in structures.
impl Pointers<'_> {
    /// See what others say of what is kept at addresses: a function that takes
    /// the address of a structure says it of each address in that.
    pub(super) fn hear(&mut self) {
        let uses = self.uses.iter().filter_map(|used| match used.way {
            Way::Taken(to) => Some((used.var, to)),
            _ => None,
        });
        let types = &self.edit.tree.types;
        let told = self.told().into_iter();
        let told = told.filter_map(|(var, ty)| Some((var, types.pointee(ty)?)));
        let mut said: Vec<(VarId, Ty)> = told.chain(uses).collect();
        while let Some((var, to)) = said.pop() {
            let mut kept = self.kept_in(var, to);
            kept.retain(|(cell, inner)| self.is_news(*cell, *inner));
            said.append(&mut kept);
        }
    }

    /// Hear what an address is of that is kept somewhere. Says whether nobody
    /// said so before.
    fn is_news(&mut self, cell: VarId, to: Ty) -> bool {
        let heard = self.heard.entry(cell).or_default();
        let is_new = !heard.contains(&to);
        if is_new {
            heard.push(to);
        }
        is_new
    }

    /// The addresses in a structure, each as what is kept there and what it is
    /// the address of.
    fn kept_in(&mut self, var: VarId, structure: Ty) -> Vec<(VarId, Ty)> {
        let root = self.root(var);
        let Some(layout) = self.edit.tree.layout(structure) else {
            return Vec::new();
        };
        let (types, within) = (&self.edit.tree.types, self.cells.within(root));
        let parts = layout.parts.iter();
        let kept = parts.filter_map(|part| {
            let cell = within.get(&part.place.into())?;
            Some((*cell, types.pointee(part.ty)?))
        });
        let kept: Vec<_> = kept.collect();
        let kept = kept.into_iter();
        kept.map(|(cell, to)| (self.root(cell), to)).collect()
    }

    /// Say of each structure that was made here what the addresses in it are
    /// those of, and forget those that no variable leads to in the end.
    pub(super) fn tell_own(&mut self) {
        for (var, ty) in std::mem::take(&mut self.own) {
            if self.known[var.index()].to != Some(ty) {
                self.edit.tree.drop_layout(ty);
                continue;
            }
            for (place, cell) in self.cells.within(var).clone() {
                self.tell_kept(ty, place, cell);
            }
        }
    }
}

impl Pointers<'_> {
    /// Say of a structure what the address is that of which is kept in it at a
    /// place. What most uses read there may be a part of that only.
    fn tell_kept(&mut self, structure: Ty, place: i64, cell: VarId) {
        let layout = self.edit.tree.layout(structure);
        let part = layout.and_then(|layout| Part::at(&layout.parts, place));
        let Some((part, to)) = part.zip(self.known_of(cell).to) else {
            return;
        };
        let ty = self.edit.tree.types.pointer(to);
        if self.holds(part.ty, ty) {
            self.edit.tree.put_part(structure, Part { ty, ..part });
        }
    }
}

/// How the uses of such a variable are written.
impl Pointers<'_> {
    /// The field that a use of the address of a structure with these parts is of.
    /// None where it is the address itself that goes on, or a number.
    pub(super) fn field_for(&self, used: &Use, structure: Ty, parts: &[Part]) -> Option<Part> {
        let part = self.part_for(parts, used)?;
        let is_field = match used.way {
            Way::Worked => false,
            _ if used.step != 0 => true,
            Way::Reached(there) => self.holds(part.ty, there),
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
        let name = tree.texts.format(format_args!("{part}"));
        let field = tree.expr(ExprKind::Member(whole, name), part.ty);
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
