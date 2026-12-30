//! The operations still to be looked at, and the values.
//!
//! The last put on is the first taken off, and an operation is on the list
//! once at most.

use rustc_hash::FxHashSet;

use crate::function::{OpId, ValueId};

#[derive(Default)]
pub(crate) struct Worklist {
    /// The operations, the next to be taken last. An operation that was taken
    /// off before its turn leaves `None` in its place, so that taking one off
    /// never moves the others.
    stack: Vec<Option<OpId>>,
    /// Where in the stack each operation waits, by the operation's number.
    place: Vec<Option<u32>>,
}

impl Worklist {
    /// Put an operation on the list, unless it is on it already.
    pub(crate) fn push(&mut self, op: OpId) {
        if self.place.len() <= op.index() {
            self.place.resize(op.index() + 1, None);
        }
        if self.place[op.index()].is_none() {
            self.place[op.index()] = Some(self.stack.len() as u32);
            self.stack.push(Some(op));
        }
    }

    /// Take off the operation put on last, if any is left.
    pub(crate) fn pop(&mut self) -> Option<OpId> {
        loop {
            if let Some(op) = self.stack.pop()? {
                self.place[op.index()] = None;
                return Some(op);
            }
        }
    }

    /// Take an operation off the list wherever it waits.
    pub(crate) fn remove(&mut self, op: OpId) {
        let waits = self.place.get_mut(op.index()).and_then(Option::take);
        if let Some(place) = waits {
            self.stack[place as usize] = None;
        }
    }
}

/// Values still to be looked at, each of them once. The last found is the
/// next.
#[derive(Default)]
pub(crate) struct Values {
    seen: FxHashSet<ValueId>,
    left: Vec<ValueId>,
}

impl Values {
    /// Look at these as well, but for those that were found before.
    pub(crate) fn add(&mut self, values: impl IntoIterator<Item = ValueId>) {
        let found = values.into_iter().filter(|value| self.seen.insert(*value));
        self.left.extend(found);
    }
}

impl From<ValueId> for Values {
    fn from(first: ValueId) -> Self {
        let mut values = Self::default();
        values.add([first]);
        values
    }
}

impl Iterator for Values {
    type Item = ValueId;

    fn next(&mut self) -> Option<ValueId> {
        self.left.pop()
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn the_last_put_on_is_the_first_taken_off() {
        let mut list = Worklist::default();
        let [a, b, c] = [3, 1, 2].map(OpId::new);
        list.push(a);
        list.push(b);
        list.push(a);
        list.push(c);
        list.remove(b);
        list.remove(b);
        assert_eq!(list.pop(), Some(c));
        assert_eq!(list.pop(), Some(a));
        assert_eq!(list.pop(), None);
        // What was taken off may be put on again.
        list.push(b);
        assert_eq!(list.pop(), Some(b));
    }
}
