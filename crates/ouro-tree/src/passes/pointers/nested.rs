//! What lies in another thing of an object is a field as well, in a union with
//! that: the last byte of a text's third word is its flag.

use std::{cmp, iter};

use super::fields::Seen;
use super::{Pointers, Use, Way};
use crate::layouts::Part;
use crate::text::Text;
use crate::tree::{BlockId, ExprId, StmtId};

/// No source has a number that is wider than this and has others in it. That is
/// how a compiler copies several at once.
const WIDEST: u32 = 8;

/// What shares its bytes needs so many uses to be a field: each leaves out one
/// cast, and a union has at least three lines of its own.
const LEAST: usize = 3;

/// So many uses of a thing are looked at, which is enough to find two that are
/// on one way.
// ponytail: an object with more of them keeps its casts where none of these is.
const LOOKED_AT: usize = 16;

/// Where a statement stands: in which block, and which one of that it is.
type Stand = (BlockId, usize);

impl Pointers<'_> {
    /// Add to the parts of an object what shares bytes with them.
    pub(super) fn add_nested(&mut self, mut uses: Vec<Use>, parts: &mut Vec<Part>) {
        // No number lies in two of these, so each is looked at by itself.
        let word = |used: &Use| used.offset.map(|offset| offset.div_euclid(WIDEST.into()));
        uses.sort_by_key(word);
        let mut nested = Vec::new();
        for uses in uses.chunk_by(|one, other| word(one) == word(other)) {
            nested.append(&mut self.nested_in(uses, parts));
        }
        parts.append(&mut nested);
        parts.sort_by_key(|part| (part.place, cmp::Reverse(part.width)));
    }

    /// What some uses reach that may share its bytes with these parts, the most
    /// used first.
    fn nested_in(&mut self, uses: &[Use], parts: &[Part]) -> Vec<Part> {
        let mut nested: Vec<Part> = Vec::new();
        let seen = self.seen_in(uses).into_iter();
        for one in seen.filter(|one| one.count >= LEAST) {
            let meets = |part: &&Part| part.place < one.end() && one.place < part.end();
            let first = parts.partition_point(|part| part.end() <= one.place);
            let near = parts[first..].iter().take_while(meets);
            let near = near.chain(nested.iter().filter(meets));
            let near: Vec<Part> = near.copied().collect();
            if self.may_share(&one, &near) && self.is_used_with(uses, &one, &near) {
                let is_second = near.iter().any(|part| part.place == one.place);
                nested.push(one.named(self.name_of(&one, is_second)));
            }
        }
        nested
    }

    /// What a thing is called. The second one that begins at a place says how
    /// many bytes it has.
    fn name_of(&mut self, one: &Seen, is_second: bool) -> Text {
        let (tree, Seen { place, width, .. }) = (&mut *self.edit.tree, one);
        if is_second {
            tree.texts.format(format_args!("field_{place:x}_{width}"))
        } else {
            tree.part_name(*place, one.ty)
        }
    }

    /// Whether one thing may share its bytes with these parts: of each two the
    /// wider one is a whole number or an address. What the others fill is only
    /// a copy of them all.
    fn may_share(&self, one: &Seen, near: &[Part]) -> bool {
        let types = &self.edit.tree.types;
        let holds = |part: &Part| {
            let wider = (part.width, part.ty).max((one.width, one.ty));
            let is_whole = types.bare(wider.1).real_bits().is_none();
            part.width != one.width && wider.0 <= WIDEST && is_whole
        };
        let inner = near.iter().filter(|part| part.width < one.width);
        let is_filled = (one.place..one.end()).all(|byte| {
            let mut inner = inner.clone();
            inner.any(|part| (part.place..part.end()).contains(&byte))
        });
        near.iter().all(holds) && !is_filled
    }

    /// Whether some way through the function comes by both one thing and each of
    /// these parts. Else two objects may have the same place, each in its turn.
    fn is_used_with(&self, uses: &[Use], one: &Seen, near: &[Part]) -> bool {
        let ways = self.ways_to(uses, one.place, one.width);
        near.iter().all(|part| {
            let others = self.ways_to(uses, part.place, part.width);
            let mut pairs = ways.iter().flat_map(|way| iter::repeat(way).zip(&others));
            pairs.any(|(one, other)| self.are_on_one_way(one, other))
        })
    }

    /// The ways to all that reach so many bytes at a place.
    fn ways_to(&self, uses: &[Use], place: u32, width: u32) -> Vec<Vec<Stand>> {
        let same = uses.iter().filter(|used| {
            let seen = self.seen_by(used);
            seen.is_some_and(|seen| (seen.place, seen.width) == (place, width))
        });
        let same = same.take(LOOKED_AT);
        same.map(|used| self.way_to(used.value)).collect()
    }

    /// Where the statements stand that hold an expression, from the outermost on.
    fn way_to(&self, expr: ExprId) -> Vec<Stand> {
        let first = self.edit.uses.stmt_of(expr);
        let holders = iter::successors(first, |stmt| self.edit.holder(*stmt));
        let stands = holders.filter_map(|stmt| self.edit.place_of(stmt));
        let mut way: Vec<Stand> = stands.collect();
        way.reverse();
        way
    }

    /// Whether some way through the function surely comes by both of two places:
    /// nothing from the first one to the second goes elsewhere.
    fn are_on_one_way(&self, one: &[Stand], other: &[Stand]) -> bool {
        let both = iter::zip(one, other).take_while(|(one, other)| one.0 == other.0);
        let Some((shared, ((block, here), (_, there)))) = both.enumerate().last() else {
            return false;
        };
        let [one, other] = [one, other].map(|way| &way[shared + 1..]);
        if here == there {
            // A statement is on the way to all that it holds. Of its sides only
            // one is taken.
            return one.is_empty() || other.is_empty();
        }
        let inside = if here < there { one } else { other };
        let between = *here.min(there)..*here.max(there);
        let tree = &*self.edit.tree;
        let goes = |stmt: &StmtId| tree.leaves(*stmt, Some(self.around));
        let mut left = inside.iter().flat_map(|(block, at)| &tree[*block][*at..]);
        !tree[*block][between].iter().any(goes) && !left.any(goes)
    }

    /// The part of an object that a use is of: of several that begin there the
    /// one that holds what is read.
    pub(super) fn part_for(&self, parts: &[Part], used: &Use) -> Option<Part> {
        let is_there = |part: &&Part| used.offset == Some(part.place.into());
        let mut here = parts.iter().filter(is_there);
        let fits = |part: &&Part| match used.way {
            Way::Reached(there) | Way::Taken(there) => self.holds(part.ty, there),
            _ => false,
        };
        here.clone().find(fits).or_else(|| here.next()).copied()
    }
}
