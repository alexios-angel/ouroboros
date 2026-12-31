//! A set of numbers a place can hold.
//!
//! Plain numbers and offsets from the stack pointer are two types, because
//! they are two kinds of number: a plain number has no sign and may fill
//! sixteen bytes, an offset has a sign.
//!
//! Where there is no set to give, a function here gives none: there are no
//! numbers, they are wider than a plain number can be, or they are offsets
//! too many to list.

use std::cmp::Ordering;
use std::rc::Rc;

use num_integer::Integer;

/// Above this many members a set is kept as an interval.
pub const EXACT: usize = 1024;
/// The widest plain number, in bits.
pub const WIDEST: u32 = 128;

/// Plain numbers of `bits` bits: every `stride`-th one from `low` to `high`.
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct Plain {
    /// How wide the place is that holds them.
    pub bits: u32,
    /// The step from one number to the next. Zero when there is one number.
    pub stride: u128,
    /// The least of them.
    pub low: u128,
    /// The greatest of them.
    pub high: u128,
    /// The numbers themselves, rising, while they are few enough to list.
    /// Without them the set is an interval.
    pub members: Option<Rc<[u128]>>,
}

/// Offsets from the stack pointer the function was entered with.
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct Stack {
    /// How wide the place is that holds them.
    pub bits: u32,
    /// The offsets, rising. They are always few enough to list.
    pub members: Rc<[i128]>,
}

/// What a place can hold.
#[derive(Clone, Debug, PartialEq, Eq)]
pub enum ValueSet {
    /// Plain numbers.
    Plain(Plain),
    /// Addresses in the function's own stack frame.
    Stack(Stack),
}

/// Whether `number` has no bit past its lowest `bits`: `number >> bits == 0`.
pub(crate) fn fits(number: u128, bits: u32) -> bool {
    bits >= WIDEST || number >> bits == 0
}

/// The width in bits of a place of `size` bytes.
pub(crate) fn bits_of(size: u32) -> Option<u32> {
    size.checked_mul(8)
}

/// Whether there are plain numbers of this width.
fn held(bits: u32) -> bool {
    (1..=WIDEST).contains(&bits)
}

/// The numbers in rising order, each once.
fn rising<T: Ord>(mut numbers: Vec<T>) -> Rc<[T]> {
    numbers.sort_unstable();
    numbers.dedup();
    numbers.into()
}

/// Whether every number of `small` is one of `big`. Both are rising.
fn holds<T: Ord>(big: &Rc<[T]>, small: &Rc<[T]>) -> bool {
    if Rc::ptr_eq(big, small) {
        return true;
    }
    match small.len().cmp(&big.len()) {
        Ordering::Greater => false,
        // Two lists as long as each other hold each other only when they are the same.
        Ordering::Equal => small == big,
        Ordering::Less => small.iter().all(|one| big.binary_search(one).is_ok()),
    }
}

/// The greatest number that divides every step from `low` to a member:
/// the stride of a listed set. Nought for a set of one number.
fn stride_of(members: &[u128], low: u128) -> u128 {
    let mut stride = 0;
    for number in members {
        stride = stride.gcd(&(number - low));
        // One divides every step that is left.
        if stride == 1 {
            break;
        }
    }
    stride
}

/// Two rising lists as one.
fn together<T: Ord + Copy>(one: &[T], other: &[T]) -> Rc<[T]> {
    rising([one, other].concat())
}

impl Plain {
    /// The set of these numbers.
    #[must_use]
    pub fn of(numbers: Vec<u128>, bits: u32) -> Option<Self> {
        let members = rising(numbers);
        let (&low, &high) = (members.first()?, members.last()?);
        held(bits).then(|| Self {
            bits,
            stride: stride_of(&members, low),
            low,
            high,
            members: (members.len() <= EXACT).then_some(members),
        })
    }

    /// The set of one number.
    #[must_use]
    pub fn one(number: u128, bits: u32) -> Option<Self> {
        Self::of(vec![number], bits)
    }

    /// Every number of `bits` bits, as an interval: what a place can hold
    /// that nothing is known of.
    #[must_use]
    pub fn whole(bits: u32) -> Option<Self> {
        held(bits).then(|| Self {
            bits,
            stride: 1,
            low: 0,
            high: u128::MAX >> (WIDEST - bits),
            members: None,
        })
    }

    /// An interval, or the exact set when it is small. None when it does
    /// not fit the width.
    ///
    /// A bound that is `None` is one below zero or past 128 bits. Either way
    /// there is no such interval.
    #[must_use]
    pub fn span(bits: u32, stride: u128, low: Option<u128>, high: Option<u128>) -> Option<Self> {
        let (low, high) = (low?, high?);
        if !held(bits) || low > high || !fits(high, bits) {
            return None;
        }
        let stride = stride.max(1);
        // One less than the count, which itself may be one more than 128 bits hold.
        let steps = (high - low) / stride;
        if steps < EXACT as u128 {
            let members = (0..=steps).map(|step| low + step * stride).collect();
            return Self::of(members, bits);
        }
        Some(Self {
            bits,
            stride,
            low,
            high: low + steps * stride,
            members: None,
        })
    }

    /// The one number the set holds, when it holds one.
    #[must_use]
    pub fn single(&self) -> Option<u128> {
        (self.low == self.high).then_some(self.low)
    }

    /// The members from `low` to `high`, or none when there are none.
    ///
    /// A bound that is `None` is one below zero or past 128 bits, which
    /// leaves no members.
    #[must_use]
    pub fn keep(&self, low: Option<u128>, high: Option<u128>) -> Option<Self> {
        let (low, high) = (low?, high?);
        if let Some(members) = &self.members {
            let kept: Vec<u128> = members
                .iter()
                .copied()
                .filter(|number| (low..=high).contains(number))
                .collect();
            return Self::of(kept, self.bits);
        }
        let stride = self.stride.max(1);
        // The first member that is not below `low`. Past 128 bits there is none.
        let first = if low <= self.low {
            Some(self.low)
        } else {
            (low - self.low)
                .div_ceil(stride)
                .checked_mul(stride)
                .and_then(|up| self.low.checked_add(up))
        };
        let last = high.min(self.high);
        let first = first.filter(|first| *first <= last)?;
        let last = first + (last - first) / stride * stride;
        Self::span(self.bits, stride, Some(first), Some(last))
    }

    /// The set without one number, or none when nothing is left. An interval
    /// only loses an end.
    #[must_use]
    pub fn without(&self, number: u128) -> Option<Self> {
        if let Some(members) = &self.members {
            let kept: Vec<u128> = members
                .iter()
                .copied()
                .filter(|member| *member != number)
                .collect();
            return Self::of(kept, self.bits);
        }
        if number == self.low {
            return self.keep(self.low.checked_add(1), Some(self.high));
        }
        if number == self.high {
            return self.keep(Some(self.low), self.high.checked_sub(1));
        }
        Some(self.clone())
    }
}

impl Stack {
    /// The set of these offsets.
    #[must_use]
    pub fn of(offsets: Vec<i128>, bits: u32) -> Option<Self> {
        let members = rising(offsets);
        (1..=EXACT)
            .contains(&members.len())
            .then_some(Self { bits, members })
    }

    /// The set of one offset.
    #[must_use]
    pub fn one(offset: i128, bits: u32) -> Self {
        Self {
            bits,
            members: Rc::from([offset]),
        }
    }

    /// The one offset the set holds, when it holds one.
    #[must_use]
    pub fn single(&self) -> Option<i128> {
        match *self.members {
            [offset] => Some(offset),
            _ => None,
        }
    }

    /// The step from one offset to the next: what divides every distance
    /// from the least. Zero when there is one offset.
    #[must_use]
    pub fn stride(&self) -> u128 {
        let low = self.members.first().copied().unwrap_or_default();
        self.members
            .iter()
            .fold(0, |found, offset| found.gcd(&offset.abs_diff(low)))
    }
}

/// The one number a set holds.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Single {
    /// A plain number, or an offset that is not below zero.
    Number(u128),
    /// An offset below zero, which is no number a mask or a bound can be.
    Below,
}

impl ValueSet {
    /// The one number the set holds, when it holds one.
    #[must_use]
    pub fn single(&self) -> Option<Single> {
        match self {
            Self::Plain(plain) => plain.single().map(Single::Number),
            Self::Stack(stack) => stack
                .single()
                .map(|offset| u128::try_from(offset).map_or(Single::Below, Single::Number)),
        }
    }

    /// The numbers of a set of plain numbers, rising, while they are listed.
    pub(crate) fn listed(&self) -> Option<&Rc<[u128]>> {
        match self {
            Self::Plain(plain) => plain.members.as_ref(),
            Self::Stack(_) => None,
        }
    }

    /// Both sets as one, or none when they are not of one kind and one
    /// width. A set that holds the other is handed back as it is.
    #[must_use]
    pub fn join(one: &Rc<Self>, other: &Rc<Self>) -> Option<Rc<Self>> {
        match (&**one, &**other) {
            (Self::Plain(mine), Self::Plain(theirs)) if mine.bits == theirs.bits => {
                let listed = mine.members.as_ref().zip(theirs.members.as_ref());
                // A set with members has the stride and the bounds of its
                // members, so the side that holds the other is the answer.
                // It is looked for first, being what most joins come to.
                if let Some((a, b)) = listed {
                    if holds(a, b) {
                        return Some(Rc::clone(one));
                    }
                    if holds(b, a) {
                        return Some(Rc::clone(other));
                    }
                }
                let stride = mine
                    .stride
                    .gcd(&theirs.stride)
                    .gcd(&mine.low.abs_diff(theirs.low));
                let (low, high) = (mine.low.min(theirs.low), mine.high.max(theirs.high));
                let Some((a, b)) = listed else {
                    let joined = Plain::span(mine.bits, stride, Some(low), Some(high));
                    return joined.map(|joined| Rc::new(Self::Plain(joined)));
                };
                let both = together(a, b);
                Some(Rc::new(Self::Plain(Plain {
                    bits: mine.bits,
                    stride,
                    low,
                    high,
                    members: (both.len() <= EXACT).then_some(both),
                })))
            }
            (Self::Stack(mine), Self::Stack(theirs)) if mine.bits == theirs.bits => {
                if holds(&mine.members, &theirs.members) {
                    return Some(Rc::clone(one));
                }
                if holds(&theirs.members, &mine.members) {
                    return Some(Rc::clone(other));
                }
                let members = together(&mine.members, &theirs.members);
                let bits = mine.bits;
                (members.len() <= EXACT).then(|| Rc::new(Self::Stack(Stack { bits, members })))
            }
            _ => None,
        }
    }
}

#[cfg(test)]
mod tests {
    use proptest::collection::vec;
    use proptest::prelude::*;

    use super::*;

    fn plain(numbers: &[u128], bits: u32) -> Rc<ValueSet> {
        let set = Plain::of(numbers.to_vec(), bits).expect("a set of these");
        Rc::new(ValueSet::Plain(set))
    }

    fn offsets(numbers: &[i128]) -> Rc<ValueSet> {
        let set = Stack::of(numbers.to_vec(), 64).expect("a set of these");
        Rc::new(ValueSet::Stack(set))
    }

    fn interval(bits: u32, stride: u128, low: u128, high: u128) -> Plain {
        Plain {
            bits,
            stride,
            low,
            high,
            members: None,
        }
    }

    fn members(set: &Plain) -> Vec<u128> {
        set.members.as_ref().expect("an exact set").to_vec()
    }

    #[test]
    fn a_set_has_the_bounds_and_the_stride_of_its_members() {
        let set = Plain::of(vec![20, 8, 14, 8], 32).expect("a set");
        assert_eq!((set.bits, set.stride, set.low, set.high), (32, 6, 8, 20));
        assert_eq!(members(&set), [8, 14, 20]);
        assert_eq!(set.single(), None);
        let one = Plain::one(7, 8).expect("a set");
        assert_eq!((one.stride, one.low, one.high), (0, 7, 7));
        assert_eq!(one.single(), Some(7));
    }

    #[test]
    fn more_numbers_than_a_set_lists_are_an_interval() {
        let most = Plain::of((0..1024).collect(), 16).expect("a set");
        assert_eq!(most.members.as_ref().map(|listed| listed.len()), Some(1024));
        let more = Plain::of((0..1025).map(|n| 2 * n).collect(), 16).expect("a set");
        assert_eq!(more, interval(16, 2, 0, 2048));
    }

    #[test]
    fn there_is_no_set_of_no_numbers_and_none_too_wide() {
        assert_eq!(Plain::of(vec![], 8), None);
        assert_eq!(Plain::of(vec![1], 129), None);
        assert_eq!(Plain::of(vec![1], 0), None);
        assert_eq!(Plain::whole(0), None);
        assert_eq!(Plain::span(0, 1, Some(0), Some(0)), None);
        assert_eq!(bits_of(16), Some(128));
        assert_eq!(bits_of(u32::MAX), None);
        assert_eq!(Plain::whole(136), None);
        assert_eq!(Plain::span(136, 1, Some(0), Some(1)), None);
        assert_eq!(Stack::of(vec![], 64), None);
    }

    #[test]
    fn a_small_span_is_listed_and_a_large_one_ends_on_a_member() {
        let small = Plain::span(8, 4, Some(3), Some(20)).expect("a span");
        assert_eq!(members(&small), [3, 7, 11, 15, 19]);
        assert_eq!((small.stride, small.high), (4, 19));
        let large = Plain::span(32, 3, Some(1), Some(5000));
        assert_eq!(large, Some(interval(32, 3, 1, 4999)));
        // 1024 numbers are listed, 1025 are not.
        let most = Plain::span(16, 1, Some(0), Some(1023));
        assert!(most.expect("a span").members.is_some());
        let more = Plain::span(16, 1, Some(0), Some(1024));
        assert_eq!(more, Some(interval(16, 1, 0, 1024)));
    }

    #[test]
    fn a_span_of_no_stride_steps_by_one() {
        let set = Plain::span(8, 0, Some(5), Some(7)).expect("a span");
        assert_eq!(members(&set), [5, 6, 7]);
        let one = Plain::span(8, 0, Some(5), Some(5)).expect("a span");
        assert_eq!((members(&one), one.stride), (vec![5], 0));
    }

    #[test]
    fn there_is_no_span_that_does_not_fit() {
        assert_eq!(Plain::span(8, 1, Some(9), Some(3)), None);
        assert_eq!(Plain::span(8, 1, Some(0), Some(256)), None);
        assert_eq!(Plain::span(8, 1, None, Some(3)), None);
        assert_eq!(Plain::span(8, 1, Some(0), None), None);
        assert!(Plain::span(8, 1, Some(0), Some(255)).is_some());
    }

    #[test]
    fn every_number_of_sixteen_bytes_is_a_span_too() {
        let all = Plain::span(128, 1, Some(0), Some(u128::MAX));
        assert_eq!(all, Some(interval(128, 1, 0, u128::MAX)));
        assert_eq!(Plain::whole(128), Some(interval(128, 1, 0, u128::MAX)));
        assert_eq!(Plain::whole(8), Some(interval(8, 1, 0, 255)));
    }

    #[test]
    fn sets_of_two_kinds_or_two_widths_do_not_join() {
        assert_eq!(ValueSet::join(&plain(&[1], 8), &plain(&[1], 16)), None);
        assert_eq!(ValueSet::join(&plain(&[0], 64), &offsets(&[0])), None);
        assert_eq!(ValueSet::join(&offsets(&[0]), &plain(&[0], 64)), None);
        let narrow = Rc::new(ValueSet::Stack(Stack::one(0, 32)));
        assert_eq!(ValueSet::join(&offsets(&[0]), &narrow), None);
    }

    #[test]
    fn the_set_that_holds_the_other_is_handed_back_itself() {
        let (big, small) = (plain(&[1, 2, 3], 8), plain(&[2, 3], 8));
        let joined = ValueSet::join(&big, &small).expect("a set");
        assert!(Rc::ptr_eq(&joined, &big));
        let joined = ValueSet::join(&small, &big).expect("a set");
        assert!(Rc::ptr_eq(&joined, &big));
        let (far, near) = (offsets(&[-16, -8]), offsets(&[-8]));
        let joined = ValueSet::join(&near, &far).expect("a set");
        assert!(Rc::ptr_eq(&joined, &far));
        let joined = ValueSet::join(&far, &near).expect("a set");
        assert!(Rc::ptr_eq(&joined, &far));
    }

    #[test]
    fn two_sets_join_to_their_members_with_the_stride_of_both() {
        let joined = ValueSet::join(&plain(&[4, 12], 8), &plain(&[6], 8));
        assert_eq!(joined, Some(plain(&[4, 6, 12], 8)));
        let joined = ValueSet::join(&offsets(&[-8]), &offsets(&[8]));
        assert_eq!(joined, Some(offsets(&[-8, 8])));
    }

    #[test]
    fn too_many_members_join_to_an_interval_that_keeps_its_bounds() {
        let evens = plain(&(0..1024).map(|n| 2 * n).collect::<Vec<_>>(), 16);
        let joined = ValueSet::join(&evens, &plain(&[4001], 16));
        let expected = interval(16, 1, 0, 4001);
        assert_eq!(joined, Some(Rc::new(ValueSet::Plain(expected))));
        // As many as a set lists are still listed.
        let fewer = plain(&(0..1023).map(|n| 2 * n).collect::<Vec<_>>(), 16);
        let joined = ValueSet::join(&fewer, &plain(&[4001], 16));
        let ValueSet::Plain(listed) = &*joined.expect("a set") else {
            panic!("plain numbers join to plain numbers");
        };
        assert_eq!(members(listed).len(), 1024);
        assert_eq!((listed.stride, listed.low, listed.high), (1, 0, 4001));
    }

    #[test]
    fn an_interval_joins_through_a_span() {
        let wide = Rc::new(ValueSet::Plain(interval(32, 4, 0, 8000)));
        let joined = ValueSet::join(&wide, &plain(&[8002], 32));
        let expected = interval(32, 2, 0, 8002);
        assert_eq!(joined, Some(Rc::new(ValueSet::Plain(expected))));
        // Every number of one byte is an interval too, and joins with itself
        // to the same numbers listed.
        let byte = Rc::new(ValueSet::Plain(interval(8, 1, 0, 255)));
        let joined = ValueSet::join(&byte, &byte).expect("a set");
        let ValueSet::Plain(listed) = &*joined else {
            panic!("plain numbers join to plain numbers");
        };
        assert_eq!(
            listed.members.as_ref().map(|listed| listed.len()),
            Some(256)
        );
        // A number wider than its place leaves no span to join into.
        let odd = Rc::new(ValueSet::Plain(interval(8, 1, 0, 300)));
        assert_eq!(ValueSet::join(&odd, &plain(&[1], 8)), None);
    }

    #[test]
    fn more_offsets_than_a_set_lists_are_no_set() {
        let low = offsets(&(0..1024).collect::<Vec<_>>());
        let high = offsets(&(1024..1026).collect::<Vec<_>>());
        assert_eq!(ValueSet::join(&low, &high), None);
        // As many as a set lists are listed still.
        let fewer = offsets(&(0..1023).collect::<Vec<_>>());
        let joined = ValueSet::join(&fewer, &offsets(&[5000]));
        let ValueSet::Stack(listed) = &*joined.expect("a set") else {
            panic!("offsets join to offsets");
        };
        assert_eq!(listed.members.len(), 1024);
        assert_eq!(Stack::of((0..1025).collect(), 64), None);
        assert!(Stack::of((0..1024).collect(), 64).is_some());
    }

    #[test]
    fn offsets_have_a_stride_too() {
        let ValueSet::Stack(set) = &*offsets(&[-24, -8, 8]) else {
            panic!("offsets are offsets");
        };
        assert_eq!((set.stride(), set.single()), (16, None));
        let one = Stack::one(-8, 64);
        assert_eq!((one.stride(), one.single()), (0, Some(-8)));
        // As a bound, an offset below zero is no number.
        assert_eq!(ValueSet::Stack(one).single(), Some(Single::Below));
        let above = ValueSet::Stack(Stack::one(8, 64));
        assert_eq!(above.single(), Some(Single::Number(8)));
        assert_eq!(offsets(&[-8, 8]).single(), None);
        assert_eq!(plain(&[7], 8).single(), Some(Single::Number(7)));
        assert_eq!(plain(&[7, 9], 8).single(), None);
    }

    #[test]
    fn keeping_a_range_of_listed_members() {
        let set = Plain::of(vec![1, 5, 9, 13], 8).expect("a set");
        let kept = set.keep(Some(5), Some(9)).expect("some");
        assert_eq!((members(&kept), kept.stride), (vec![5, 9], 4));
        assert_eq!(set.keep(Some(6), Some(8)), None);
        assert_eq!(set.keep(None, Some(8)), None);
        assert_eq!(set.keep(Some(0), None), None);
        assert_eq!(set.keep(Some(9), Some(5)), None);
    }

    #[test]
    fn keeping_a_range_of_an_interval_starts_and_ends_on_members() {
        let set = interval(32, 4, 2, 8002);
        let kept = set.keep(Some(3), Some(7999));
        assert_eq!(kept, Some(interval(32, 4, 6, 7998)));
        let kept = set.keep(Some(0), Some(9000));
        assert_eq!(kept, Some(interval(32, 4, 2, 8002)));
        // Few enough are left to list.
        let kept = set.keep(Some(7), Some(20)).expect("some");
        assert_eq!(members(&kept), [10, 14, 18]);
        assert_eq!(set.keep(Some(8003), Some(9000)), None);
        assert_eq!(set.keep(Some(3), Some(5)), None);
        // The first member past the range may be past every number there is.
        let top = interval(128, u128::MAX / 2, 0, u128::MAX - 1);
        assert_eq!(top.keep(Some(u128::MAX), Some(u128::MAX)), None);
    }

    #[test]
    fn a_listed_set_loses_any_member_and_an_interval_only_an_end() {
        let set = Plain::of(vec![1, 5, 9], 8).expect("a set");
        let left = set.without(5).expect("some");
        assert_eq!((members(&left), left.stride), (vec![1, 9], 8));
        assert_eq!(set.without(4), Some(set.clone()));
        assert_eq!(Plain::one(3, 8).expect("a set").without(3), None);
        let wide = interval(32, 4, 2, 8002);
        assert_eq!(wide.without(2), Some(interval(32, 4, 6, 8002)));
        assert_eq!(wide.without(8002), Some(interval(32, 4, 2, 7998)));
        assert_eq!(wide.without(6), Some(wide.clone()));
        // An interval of one number is left with none, even the last number there is.
        assert_eq!(
            interval(128, 1, u128::MAX, u128::MAX).without(u128::MAX),
            None
        );
        assert_eq!(interval(8, 1, 0, 0).without(0), None);
    }

    /// Up to as many numbers as a set lists, each so many steps from one start.
    fn steps() -> impl Strategy<Value = Vec<u128>> {
        prop_oneof![vec(0..40_u128, 1..=40), vec(0..4096_u128, 1..=EXACT)]
    }

    proptest! {
        /// The short cuts of a join give what the numbers of both sides give as one set.
        #[test]
        fn a_join_is_the_set_of_the_numbers_of_both_sides(
            start in 0..1_u128 << 16,
            step in 1..25_u128,
            one in steps(),
            other in steps(),
            within in any::<bool>(),
        ) {
            let spread = |steps: &[u128]| steps.iter().map(|n| start + n * step).collect::<Vec<_>>();
            let one = spread(&one);
            // Half the time every number of the other side is one of this side too.
            let other = if within { one[..one.len().div_ceil(2)].to_vec() } else { spread(&other) };
            let whole = plain(&[one.clone(), other.clone()].concat(), 32);
            let (one, other) = (plain(&one, 32), plain(&other, 32));
            prop_assert_eq!(ValueSet::join(&one, &other), Some(Rc::clone(&whole)));
            prop_assert_eq!(ValueSet::join(&other, &one), Some(whole));
        }
    }
}
