//! What is kept at the addresses that variables hold. An address may be kept
//! there, and what that leads to has a type of its own: `p->next->size`.
//!
//! What is kept so many bytes past an address is a cell. All that is read from
//! it holds the same, as all does that is read from one variable, and what it
//! is set to. So a cell counts as one more variable here, with a number after
//! those of all others. Two variables that hold the same address lead to the
//! same cells.

use std::collections::BTreeMap;

use rustc_hash::FxHashMap;
use smallvec::SmallVec;

use super::{Known, Pointers, Use, Way};
use crate::tree::{ExprId, ExprKind, VarId};
use crate::ty::Ty;
use crate::uses::Above;

/// What is read and written at the addresses that a variable holds.
#[derive(Clone, Copy)]
pub(super) struct Reach {
    there: There,
    /// How many bytes from there the last of it ends.
    end: u64,
}

#[derive(Clone, Copy, PartialEq, Eq)]
enum There {
    Nothing,
    /// All of it has this type.
    One(Ty),
    Several,
}

impl Reach {
    /// What is known before anything was seen.
    pub const NOTHING: Self = Self {
        there: There::Nothing,
        end: 0,
    };

    /// All that two of them say.
    pub fn and(self, other: Self) -> Self {
        let there = match (self.there, other.there) {
            (There::Nothing, there) | (there, There::Nothing) => there,
            (one, two) if one == two => one,
            _ => There::Several,
        };
        let end = self.end.max(other.end);
        Self { there, end }
    }
}

/// The cells of a function.
pub(super) struct Cells {
    /// The number of the first.
    first: usize,
    /// By the variable that stands for all that hold an address: what is kept
    /// so many bytes past it.
    within: Vec<BTreeMap<i64, VarId>>,
    /// Where each cell is read or set.
    places: Vec<SmallVec<[ExprId; 2]>>,
    /// The cell that is read or set at a place.
    at: FxHashMap<ExprId, VarId>,
}

impl Cells {
    /// None yet, for a function with so many variables.
    pub fn after(vars: usize) -> Self {
        Self {
            first: vars,
            within: vec![BTreeMap::new(); vars],
            places: Vec::new(),
            at: FxHashMap::default(),
        }
    }

    /// Every cell.
    pub fn all(&self) -> impl Iterator<Item = VarId> + use<> {
        (self.first..self.within.len()).map(VarId::new)
    }

    /// Whether a variable is a cell.
    pub const fn has(&self, var: VarId) -> bool {
        var.index() >= self.first
    }

    /// Where a cell is read or set.
    pub fn places(&self, cell: VarId) -> &[ExprId] {
        &self.places[cell.index() - self.first]
    }

    /// The cells past the addresses that a variable holds which stands for
    /// others.
    pub fn within(&self, var: VarId) -> &BTreeMap<i64, VarId> {
        &self.within[var.index()]
    }
}

impl Pointers<'_> {
    /// Have what is read or set at an address be known as what is kept there,
    /// where that may be an address itself. Each part of an object of the frame
    /// may be for something else later on.
    pub(super) fn enter(&mut self, used: &mut Use) {
        let is_word = used.way == Way::Reached(Ty::unsigned(self.word));
        let is_object = self.is_object(used.var);
        if let Some(offset) = used.offset.filter(|_| is_word && !is_object)
            && let Some(place) = self.place_at(used.value)
            && (self.edit.read_of(place).is_some() || self.edit.set_alone(place).is_some())
        {
            let cell = self.cell(used.var, offset);
            used.cell = Some(cell);
            self.cells.places[cell.index() - self.cells.first].push(place);
            self.cells.at.insert(place, cell);
            self.see_place(cell, place);
        }
    }

    /// The cell so many bytes past the addresses that a variable holds.
    fn cell(&mut self, var: VarId, offset: i64) -> VarId {
        let root = self.root(var);
        let next = VarId::new(self.known.len());
        let within = &mut self.cells.within[root.index()];
        let found = *within.entry(offset).or_insert(next);
        if found == next {
            self.known.push(Known {
                is_free: true,
                ..Known::under(next)
            });
            self.cells.within.push(BTreeMap::new());
            self.cells.places.push(SmallVec::new());
        }
        found
    }

    /// The place that is read or set at an address, where that is cast to one of
    /// what is there.
    pub(super) fn place_at(&self, address: ExprId) -> Option<ExprId> {
        let Above::Expr(cast) = self.edit.uses.above(address) else {
            return None;
        };
        let Above::Expr(place) = self.edit.uses.above(cast) else {
            return None;
        };
        let is_there = matches!(self.edit.tree[place].kind, ExprKind::Deref(at) if at == cast);
        is_there.then_some(place)
    }

    /// The variable or the cell that a place is.
    pub(super) fn holder_of(&self, place: ExprId) -> Option<VarId> {
        let cell = || self.cells.at.get(&place).copied();
        self.edit.tree.var_of(place).or_else(cell)
    }

    /// The variable or the cell that a value is read from.
    pub(super) fn read_from(&self, value: ExprId) -> Option<VarId> {
        match self.edit.tree[value].kind {
            ExprKind::Read(place) => self.holder_of(place),
            _ => None,
        }
    }

    /// The type of what a variable holds, before any was changed.
    pub(super) fn held(&self, var: VarId) -> Ty {
        if self.cells.has(var) {
            Ty::unsigned(self.word)
        } else {
            self.edit.tree[var].ty
        }
    }

    /// Have two hold the same addresses from now on, and so what is kept there.
    pub(super) fn unite(&mut self, one: VarId, two: VarId) {
        let mut same = vec![(one, two)];
        while let Some((one, two)) = same.pop() {
            let (one, two) = (self.root(one), self.root(two));
            if one == two {
                continue;
            }
            let gone = self.known[two.index()];
            self.known[two.index()].above = one;
            let known = &mut self.known[one.index()];
            known.is_address |= gone.is_address;
            known.is_number |= gone.is_number;
            known.reach = known.reach.and(gone.reach);
            for (offset, cell) in std::mem::take(&mut self.cells.within[two.index()]) {
                let known = self.cells.within[one.index()].entry(offset).or_insert(cell);
                same.push((*known, cell));
            }
        }
    }

    /// What a use says of what is at the addresses that a variable holds.
    pub(super) fn reach_of(&self, used: &Use) -> Reach {
        let (Way::Reached(ty) | Way::Taken(ty)) = used.way else {
            return Reach::NOTHING;
        };
        if ty == Ty::VOID {
            return Reach::NOTHING;
        }
        let end = used.offset.zip(self.size_of(ty));
        let end = end.map(|(offset, size)| offset.saturating_add_unsigned(size).max(0) as u64);
        Reach {
            there: There::One(ty),
            end: end.unwrap_or(u64::MAX),
        }
    }

    /// Have those that hold addresses in the same array know what the other
    /// does: what one leads to, the other does too, so many elements further on.
    /// Two places of one structure lead to different things.
    pub(super) fn join_apart(&mut self) {
        for (one, two, step) in std::mem::take(&mut self.apart) {
            if self.are_elements(one, two, step) {
                self.unite(one, two);
            }
        }
    }

    /// Whether two addresses that are so many bytes from each other are those of
    /// elements of one array.
    fn are_elements(&mut self, one: VarId, two: VarId, step: u64) -> bool {
        let reach = [one, two].map(|var| self.known_of(var).reach);
        let [first, second] = reach.map(|reach| reach.there);
        let is_one = first == second && first != There::Several;
        first == There::Nothing
            || second == There::Nothing
            || reach.iter().all(|reach| reach.end <= step)
            || is_one && !self.leads_on(one) && !self.leads_on(two)
    }

    /// Whether something that is kept at the addresses a variable holds is an
    /// address itself.
    fn leads_on(&mut self, var: VarId) -> bool {
        let root = self.root(var);
        let cells: SmallVec<[VarId; 4]> = self.cells.within(root).values().copied().collect();
        cells.iter().any(|cell| self.known_of(*cell).is_address)
    }

    /// The variables that stand for others, each after those cells that it leads
    /// to, where they don't go round in a circle.
    pub(super) fn inner_first(&mut self) -> Vec<VarId> {
        let mut is_seen = vec![false; self.known.len()];
        let mut order = Vec::new();
        let all = (0..self.known.len()).rev().map(VarId::new);
        let mut stack: Vec<_> = all.map(|var| (var, false)).collect();
        while let Some((var, is_done)) = stack.pop() {
            let var = self.root(var);
            if is_done {
                order.push(var);
            } else if !std::mem::replace(&mut is_seen[var.index()], true) {
                stack.push((var, true));
                let within = self.cells.within(var).values();
                stack.extend(within.map(|cell| (*cell, false)));
            }
        }
        order
    }
}
