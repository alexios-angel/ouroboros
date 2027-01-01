//! Where in the frame the pointers began that loops move on.
//!
//! A loop over an array goes on until its pointer is the address of what comes
//! after that. So whoever meets a comparison with an address asks where the
//! other side began. Code that picks one of many addresses step by step
//! compares at each step, and from each the way back is longer. So what was
//! found on the way back from one pointer is kept for the next.

use rustc_hash::FxHashMap;

use crate::Stop;
use crate::function::ValueId;
use crate::worklist::Values;

/// Where a value began: how far from the stack pointer on entry. None when that
/// may have been in more than one place, or outside the frame.
type Began = Option<i64>;

/// What is known so far of where pointers began.
#[derive(Default)]
pub(super) struct Beginnings {
    /// Those that were looked at, each once.
    reached: Values,
    /// What each was moved on to, or handed on as.
    became: FxHashMap<ValueId, Vec<ValueId>>,
    began: FxHashMap<ValueId, Began>,
}

impl Beginnings {
    /// Where a pointer began that a loop moves on by constants. `at` says where
    /// an address of the frame is, and `came_from` what any other value was
    /// before, or that it began outside.
    pub(super) fn of(
        &mut self,
        pointer: ValueId,
        at: impl Fn(ValueId) -> Began,
        came_from: impl Fn(ValueId) -> Result<Option<Vec<ValueId>>, Stop>,
    ) -> Result<Began, Stop> {
        let mut told = Vec::new();
        self.reached.add([pointer]);
        while let Some(one) = self.reached.next() {
            let place = at(one);
            let from = if place.is_none() {
                came_from(one)?
            } else {
                None
            };
            let Some(from) = from else {
                told.push((one, place));
                continue;
            };
            for before in from {
                // Nothing more is found of what an earlier pointer came from.
                told.extend(self.began.get(&before).map(|place| (one, *place)));
                self.became.entry(before).or_default().push(one);
                self.reached.add([before]);
            }
        }
        while let Some((one, place)) = told.pop() {
            told.extend(self.tell(one, place));
        }
        Ok(self.began.get(&pointer).copied().flatten())
    }

    /// Note where a value may have begun. If that is new, give what it became:
    /// each of those may have begun there too.
    fn tell(&mut self, one: ValueId, place: Began) -> Vec<(ValueId, Began)> {
        let known = self.began.get(&one).copied();
        let place = place.filter(|_| known.is_none_or(|known| known == place));
        if known == Some(place) {
            return Vec::new();
        }
        self.began.insert(one, place);
        let became = self.became.get(&one).into_iter().flatten();
        became.map(|after| (*after, place)).collect()
    }
}

#[cfg(test)]
mod tests {
    use std::cell::Cell;

    use proptest::collection::vec;
    use proptest::prelude::*;

    use super::*;

    /// What a made-up value is.
    #[derive(Clone, Debug)]
    enum Made {
        At(i64),
        Outside,
        From(Vec<usize>),
    }

    /// Ask for all of these in this order, and give how many values were looked
    /// at for it.
    fn began(made: &[Made], pointers: &[usize]) -> (Vec<Began>, usize) {
        let looks = Cell::new(0);
        let at = |value: ValueId| match &made[value.index()] {
            Made::At(place) => Some(*place),
            _ => None,
        };
        let came_from = |value: ValueId| {
            looks.set(looks.get() + 1);
            Ok(match &made[value.index()] {
                Made::From(from) => Some(from.iter().copied().map(ValueId::new).collect()),
                _ => None,
            })
        };
        let mut beginnings = Beginnings::default();
        let pointers = pointers.iter().copied().map(ValueId::new);
        let places = pointers.map(|pointer| beginnings.of(pointer, at, came_from).unwrap());
        (places.collect(), looks.get())
    }

    /// The same for one, told by all that it may have been.
    fn told(made: &[Made], pointer: usize) -> Began {
        let mut reached = Values::from(ValueId::new(pointer));
        let mut places = Vec::new();
        while let Some(one) = reached.next() {
            match &made[one.index()] {
                Made::At(place) => places.push(*place),
                Made::Outside => return None,
                Made::From(from) => reached.add(from.iter().copied().map(ValueId::new)),
            }
        }
        places.dedup();
        places.pop().filter(|_| places.is_empty())
    }

    fn some() -> impl Strategy<Value = Vec<Made>> {
        let one = prop_oneof![
            1 => (0..2_i64).prop_map(Made::At),
            1 => Just(Made::Outside),
            6 => vec(0..12_usize, 0..3).prop_map(Made::From),
        ];
        vec(one, 12)
    }

    proptest! {
        #![proptest_config(ProptestConfig::with_cases(2_000))]
        #[test]
        fn what_was_found_for_others_changes_nothing(
            made in some(),
            pointers in vec(0..12_usize, 1..12),
        ) {
            let told: Vec<_> = pointers.iter().map(|one| told(&made, *one)).collect();
            let (began, looks) = began(&made, &pointers);
            prop_assert_eq!(began, told);
            prop_assert!(looks <= made.len());
        }
    }

    #[test]
    fn each_value_is_looked_at_once_however_many_ask() {
        let mut made = vec![Made::At(16)];
        made.extend((1..1000).map(|one| Made::From(vec![one - 1, 0])));
        let all: Vec<_> = (0..1000).collect();
        assert_eq!(began(&made, &all), (vec![Some(16); 1000], 999));
    }
}
