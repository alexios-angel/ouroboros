//! What a branch taken one way says of what it tested: `_along` and
//! `_narrow` of `analysis/vsa.py`.

use std::borrow::Cow;
use std::rc::Rc;

use ouro_sleigh::pcode::CONST_SPACE;

use crate::Stop;
use crate::evaluate::mask;
use crate::graph::{Graph, Node};
use crate::opcode::{CBRANCH, INT_EQUAL, INT_LESS, INT_NOTEQUAL, INT_SLESS, INT_SLESSEQUAL};
use crate::state::{Comparison, Key, State, Test, Tested};
use crate::step::{input, signed_step};
use crate::value_set::{Plain, ValueSet, bits_of, fits};

/// The state the edge from `node` to its successor at `successor` carries,
/// given the state past the node: `_along`. None when the edge cannot be
/// taken.
pub(crate) fn along<'a>(
    graph: &Graph,
    node: &Node,
    after: &'a State,
    successor: usize,
) -> Result<Option<Cow<'a, State>>, Stop> {
    let unchanged = Ok(Some(Cow::Borrowed(after)));
    let Some(branch) = node.ops.last().filter(|op| op.opcode == CBRANCH) else {
        return unchanged;
    };
    if node.successors.len() != 2 {
        return unchanged;
    }
    let Some(test) = after.tests.get(&Key::of(input(branch, 1)?)) else {
        return unchanged;
    };
    let target = branch.inputs[0];
    let to = graph.nodes[successor].label;
    let taken = if target.space == CONST_SPACE {
        // A branch inside the instruction, by a count of operations.
        let last = i128::from(node.label.1) + node.ops.len() as i128 - 1;
        to.0 == node.label.0 && i128::from(to.1) == last + signed_step(&target)
    } else {
        to == (target.offset, 0)
    };
    let mut state = after.clone();
    let can = narrow(&mut state, test, taken)?;
    Ok(can.then_some(Cow::Owned(state)))
}

/// Apply what `test` being `holds` says. False when that cannot be: `_narrow`.
pub(crate) fn narrow(state: &mut State, test: &Test, holds: bool) -> Result<bool, Stop> {
    let (first, second, both) = match &test.what {
        Tested::Compared(comparison) => return compared(state, comparison, holds),
        Tested::Not(inner) => return narrow(state, inner, !holds),
        Tested::And(first, second) => (first, second, holds),
        Tested::Or(first, second) => (first, second, !holds),
    };
    if both {
        return Ok(narrow(state, first, holds)? && narrow(state, second, holds)?);
    }
    // One or the other: what holds is what both ways leave possible.
    let (mut one, mut other) = (state.clone(), state.clone());
    let ways = (
        narrow(&mut one, first, holds)?,
        narrow(&mut other, second, holds)?,
    );
    state.values = match ways {
        (false, false) => return Ok(false),
        (true, false) => one.values,
        (false, true) => other.values,
        (true, true) => State::join(&one, &other)?.values,
    };
    Ok(true)
}

/// Apply what a comparison of a place with a number says of the place.
fn compared(state: &mut State, test: &Comparison, holds: bool) -> Result<bool, Stop> {
    let Comparison {
        name,
        key,
        number,
        subject_first,
        ..
    } = *test;
    if state.version(&key) != test.version {
        return Ok(true);
    }
    let equality = matches!(name, INT_EQUAL | INT_NOTEQUAL);
    if test.moved && !equality {
        // An order test on a place plus a number says nothing simple once it can wrap.
        return Ok(true);
    }
    let bits = bits_of(key.size)?;
    let full = mask(key.size)?;
    let number = number as u128 & full;
    let now = match state.values.get(&key).map(|now| &**now) {
        Some(ValueSet::Stack(_)) => return Ok(true),
        Some(ValueSet::Plain(now)) => now.clone(),
        None => Plain::whole(bits)?,
    };
    if matches!(name, INT_SLESS | INT_SLESSEQUAL)
        && !(fits(number, bits - 1) && fits(now.high, bits - 1))
    {
        // Signed order is unsigned order while both sides are below the sign bit.
        return Ok(true);
    }
    let new = if equality {
        if (name == INT_EQUAL) == holds {
            now.keep(Some(number), Some(number))?
        } else {
            now.without(number)?
        }
    } else {
        let strict = matches!(name, INT_LESS | INT_SLESS);
        // The numbers on the lower side of the bound end at `under`, and
        // those on the upper side start at `over`. Either may be no number.
        let lower_holds = subject_first == holds;
        let bound_is_lower = strict != subject_first;
        let (under, over) = if bound_is_lower {
            (Some(number), number.checked_add(1))
        } else {
            (number.checked_sub(1), Some(number))
        };
        if lower_holds {
            now.keep(Some(0), under)?
        } else {
            now.keep(over, Some(full))?
        }
    };
    let Some(new) = new else {
        return Ok(false);
    };
    if new != now || !state.values.contains_key(&key) {
        let version = state.version(&key);
        let listed = new.members.is_some();
        let new = Rc::new(ValueSet::Plain(new));
        state.values.insert(key, Rc::clone(&new));
        if listed {
            // Places that are this one plus nothing narrow with it.
            let also: Vec<Key> = state
                .same
                .iter()
                .filter(|(other, fact)| {
                    fact.key == key && fact.version == version && other.size == key.size
                })
                .filter(|(_, fact)| fact.add == 0)
                .map(|(other, _)| *other)
                .collect();
            for other in also {
                state.values.insert(other, Rc::clone(&new));
            }
        }
    }
    Ok(true)
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::TOO_WIDE;
    use crate::opcode::{COPY, INT_LESSEQUAL};
    use crate::state::Same;
    use crate::testing::{constant, interval, memory, numbers, offsets, op, register};

    const PLACE: u64 = 0x100;

    fn place() -> Key {
        Key::of(&register(PLACE, 1))
    }

    /// A state in which the place was written once, and holds these.
    fn holding(set: Option<Rc<ValueSet>>) -> State {
        let mut state = State::default();
        state.set(place(), set);
        state
    }

    fn test(name: u32, number: i128, subject_first: bool) -> Rc<Test> {
        Test::compared(Comparison {
            name,
            key: place(),
            version: 1,
            number,
            subject_first,
            moved: false,
        })
    }

    /// What became of the place when a test was taken to hold, or not to.
    #[derive(Debug, PartialEq)]
    enum Narrowed {
        /// That cannot be.
        Never,
        /// It can, and the place then holds this. None is nothing known.
        To(Option<Rc<ValueSet>>),
    }

    fn narrowed(state: &State, test: &Test, holds: bool) -> Narrowed {
        let mut state = state.clone();
        if narrow(&mut state, test, holds).expect("no stop") {
            Narrowed::To(state.values.get(&place()).cloned())
        } else {
            Narrowed::Never
        }
    }

    fn to(listed: &[u128]) -> Narrowed {
        Narrowed::To(Some(numbers(listed, 8)))
    }

    #[test]
    fn an_equality_keeps_the_number_or_takes_it_out() {
        let state = holding(Some(numbers(&[1, 5, 9], 8)));
        for (name, equal) in [(INT_EQUAL, true), (INT_NOTEQUAL, false)] {
            for first in [true, false] {
                let test = test(name, 5, first);
                assert_eq!(narrowed(&state, &test, equal), to(&[5]));
                assert_eq!(narrowed(&state, &test, !equal), to(&[1, 9]));
                let absent = self::test(name, 4, first);
                assert_eq!(narrowed(&state, &absent, equal), Narrowed::Never);
                assert_eq!(narrowed(&state, &absent, !equal), to(&[1, 5, 9]));
            }
        }
        // The one number a place holds cannot be other than itself.
        let one = holding(Some(numbers(&[5], 8)));
        assert_eq!(
            narrowed(&one, &test(INT_EQUAL, 5, true), false),
            Narrowed::Never
        );
    }

    #[test]
    fn an_order_keeps_one_side_of_the_bound() {
        let state = holding(Some(numbers(&[1, 5, 9], 8)));
        // place < 5, place <= 5
        let less = test(INT_LESS, 5, true);
        assert_eq!(narrowed(&state, &less, true), to(&[1]));
        assert_eq!(narrowed(&state, &less, false), to(&[5, 9]));
        let at_most = test(INT_LESSEQUAL, 5, true);
        assert_eq!(narrowed(&state, &at_most, true), to(&[1, 5]));
        assert_eq!(narrowed(&state, &at_most, false), to(&[9]));
        // 5 < place, 5 <= place
        let more = test(INT_LESS, 5, false);
        assert_eq!(narrowed(&state, &more, true), to(&[9]));
        assert_eq!(narrowed(&state, &more, false), to(&[1, 5]));
        let at_least = test(INT_LESSEQUAL, 5, false);
        assert_eq!(narrowed(&state, &at_least, true), to(&[5, 9]));
        assert_eq!(narrowed(&state, &at_least, false), to(&[1]));
    }

    #[test]
    fn a_bound_at_either_end_leaves_one_side_with_no_numbers() {
        let state = holding(Some(numbers(&[0, 255], 8)));
        // Nothing is below nought, and nothing is above the greatest.
        assert_eq!(
            narrowed(&state, &test(INT_LESS, 0, true), true),
            Narrowed::Never
        );
        assert_eq!(
            narrowed(&state, &test(INT_LESS, 0, true), false),
            to(&[0, 255])
        );
        assert_eq!(
            narrowed(&state, &test(INT_LESSEQUAL, 0, false), false),
            Narrowed::Never
        );
        assert_eq!(
            narrowed(&state, &test(INT_LESSEQUAL, 255, true), false),
            Narrowed::Never
        );
        assert_eq!(
            narrowed(&state, &test(INT_LESS, 255, false), true),
            Narrowed::Never
        );
        assert_eq!(
            narrowed(&state, &test(INT_LESS, 255, false), false),
            to(&[0, 255])
        );
        // At sixteen bytes the number past the greatest is no number at all.
        let wide = Key::of(&register(PLACE, 16));
        let mut state = State::default();
        state.set(wide, Some(numbers(&[0, u128::MAX], 128)));
        let top = Comparison {
            name: INT_LESSEQUAL,
            key: wide,
            version: 1,
            number: -1,
            subject_first: true,
            moved: false,
        };
        assert_eq!(compared(&mut state.clone(), &top, false), Ok(false));
        assert_eq!(compared(&mut state, &top, true), Ok(true));
    }

    #[test]
    fn a_number_is_cut_to_the_width_of_the_place() {
        let state = holding(Some(numbers(&[1, 255], 8)));
        // Minus one is 255 in one byte, and 0x105 is 5.
        assert_eq!(
            narrowed(&state, &test(INT_EQUAL, -1, true), true),
            to(&[255])
        );
        assert_eq!(
            narrowed(&state, &test(INT_LESS, 0x105, true), true),
            to(&[1])
        );
    }

    #[test]
    fn signed_order_is_followed_below_the_sign_bit_only() {
        let small = holding(Some(numbers(&[1, 5, 9], 8)));
        assert_eq!(narrowed(&small, &test(INT_SLESS, 5, true), true), to(&[1]));
        assert_eq!(
            narrowed(&small, &test(INT_SLESSEQUAL, 5, false), true),
            to(&[5, 9])
        );
        // A bound or a member with the sign bit set: nothing is said.
        assert_eq!(
            narrowed(&small, &test(INT_SLESS, 0x80, true), true),
            to(&[1, 5, 9])
        );
        let signed = holding(Some(numbers(&[1, 0x80], 8)));
        assert_eq!(
            narrowed(&signed, &test(INT_SLESS, 5, true), true),
            to(&[1, 0x80])
        );
        assert_eq!(narrowed(&signed, &test(INT_LESS, 5, true), true), to(&[1]));
    }

    #[test]
    fn a_place_nothing_is_known_of_is_taken_to_hold_every_number() {
        let unknown = holding(None);
        assert_eq!(
            narrowed(&unknown, &test(INT_LESS, 3, true), true),
            to(&[0, 1, 2])
        );
        assert_eq!(
            narrowed(&unknown, &test(INT_EQUAL, 7, true), true),
            to(&[7])
        );
        // Without one number in its middle it is the same interval, now written down.
        let all = Narrowed::To(Some(interval(8, 1, 0, 255)));
        assert_eq!(narrowed(&unknown, &test(INT_EQUAL, 7, true), false), all);
        let most = Narrowed::To(Some(numbers(&(1..=255).collect::<Vec<_>>(), 8)));
        assert_eq!(narrowed(&unknown, &test(INT_EQUAL, 0, true), false), most);
        // An interval that is written down and does not change stays as it is.
        let written = holding(Some(interval(8, 1, 0, 255)));
        let mut state = written.clone();
        assert_eq!(
            narrow(&mut state, &test(INT_EQUAL, 7, true), false),
            Ok(true)
        );
        let (was, is) = (&written.values[&place()], &state.values[&place()]);
        assert!(Rc::ptr_eq(was, is));
    }

    #[test]
    fn a_stale_or_a_moved_test_and_a_stack_address_say_nothing() {
        let state = holding(Some(numbers(&[1, 5, 9], 8)));
        let stale = Test::compared(Comparison {
            name: INT_EQUAL,
            key: place(),
            version: 2,
            number: 5,
            subject_first: true,
            moved: false,
        });
        assert_eq!(narrowed(&state, &stale, true), to(&[1, 5, 9]));
        let moved = |name| {
            Test::compared(Comparison {
                name,
                key: place(),
                version: 1,
                number: 5,
                subject_first: true,
                moved: true,
            })
        };
        // An equality of a moved place is followed, an order is not.
        assert_eq!(narrowed(&state, &moved(INT_LESS), true), to(&[1, 5, 9]));
        assert_eq!(narrowed(&state, &moved(INT_EQUAL), true), to(&[5]));
        assert_eq!(narrowed(&state, &moved(INT_NOTEQUAL), true), to(&[1, 9]));
        let frame = holding(Some(offsets(&[0])));
        let unchanged = Narrowed::To(Some(offsets(&[0])));
        assert_eq!(narrowed(&frame, &test(INT_EQUAL, 5, true), true), unchanged);
    }

    #[test]
    fn places_that_are_the_place_narrow_with_it() {
        let mut state = holding(Some(numbers(&[1, 5, 9], 8)));
        let fact = |version, add| Same {
            key: place(),
            version,
            add,
        };
        let copy = Key::of(&register(0x200, 1));
        let stale = Key::of(&register(0x201, 1));
        let moved = Key::of(&register(0x202, 1));
        let wider = Key::of(&register(0x203, 2));
        let other = Key::of(&register(0x204, 1));
        state.same.insert(copy, fact(1, 0));
        state.same.insert(stale, fact(0, 0));
        state.same.insert(moved, fact(1, 1));
        state.same.insert(wider, fact(1, 0));
        let elsewhere = Same {
            key: copy,
            version: 1,
            add: 0,
        };
        state.same.insert(other, elsewhere);
        assert_eq!(narrow(&mut state, &test(INT_LESS, 6, true), true), Ok(true));
        let keys: Vec<Key> = state.values.keys().copied().collect();
        assert_eq!(keys, [place(), copy]);
        assert!(Rc::ptr_eq(&state.values[&place()], &state.values[&copy]));
        assert_eq!(state.values[&copy], numbers(&[1, 5], 8));
        // A narrowing that changes nothing writes nothing.
        let mut state = holding(Some(numbers(&[1, 5], 8)));
        state.same.insert(copy, fact(1, 0));
        assert_eq!(narrow(&mut state, &test(INT_LESS, 6, true), true), Ok(true));
        assert_eq!(state.values.len(), 1);
        // An interval narrows alone.
        let word = Key::of(&register(PLACE, 2));
        let twin = Key::of(&register(0x210, 2));
        let mut state = State::default();
        state.set(word, Some(interval(16, 1, 0, 5000)));
        let whole = Same {
            key: word,
            version: 1,
            add: 0,
        };
        state.same.insert(twin, whole);
        let order = Test::compared(Comparison {
            name: INT_LESS,
            key: word,
            version: 1,
            number: 3000,
            subject_first: true,
            moved: false,
        });
        assert_eq!(narrow(&mut state, &order, true), Ok(true));
        assert_eq!(state.values.len(), 1);
        assert_eq!(state.values[&word], interval(16, 1, 0, 2999));
    }

    #[test]
    fn the_opposite_and_both_of_two_tests() {
        let state = holding(Some(numbers(&[1, 5, 9], 8)));
        let (low, high) = (test(INT_LESS, 9, true), test(INT_LESS, 1, false));
        let not = Test::not(&low).expect("two deep");
        assert_eq!(narrowed(&state, &not, true), to(&[9]));
        assert_eq!(narrowed(&state, &not, false), to(&[1, 5]));
        // 1 < place and place < 9
        let both = Test::pair(false, &low, &high).expect("two deep");
        assert_eq!(narrowed(&state, &both, true), to(&[5]));
        // Not both: at most 1, or at least 9.
        assert_eq!(narrowed(&state, &both, false), to(&[1, 9]));
        // Both of two tests that cannot both hold cannot be.
        let never = Test::pair(false, &test(INT_LESS, 5, true), &test(INT_LESS, 5, false));
        assert_eq!(
            narrowed(&state, &never.expect("two deep"), true),
            Narrowed::Never
        );
    }

    #[test]
    fn either_of_two_tests_is_what_both_ways_leave_possible() {
        let state = holding(Some(numbers(&[1, 5, 9], 8)));
        let (low, high) = (test(INT_LESS, 5, true), test(INT_LESS, 5, false));
        let either = Test::pair(true, &low, &high).expect("two deep");
        assert_eq!(narrowed(&state, &either, true), to(&[1, 9]));
        // Neither: at least 5 and at most 5.
        assert_eq!(narrowed(&state, &either, false), to(&[5]));
        // One way that cannot be leaves the other.
        let never = test(INT_LESS, 0, true);
        let one = Test::pair(true, &never, &high).expect("two deep");
        assert_eq!(narrowed(&state, &one, true), to(&[9]));
        let one = Test::pair(true, &high, &never).expect("two deep");
        assert_eq!(narrowed(&state, &one, true), to(&[9]));
        let none = Test::pair(true, &never, &never).expect("two deep");
        assert_eq!(narrowed(&state, &none, true), Narrowed::Never);
        // Both of two tests failing is either of them failing, the other way round.
        let nor = Test::pair(false, &low, &high).expect("two deep");
        assert_eq!(narrowed(&state, &nor, false), to(&[1, 5, 9]));
    }

    #[test]
    fn a_comparison_of_a_place_wider_than_the_twin_holds_stops_it() {
        let wide = Key::of(&register(PLACE, 32));
        let mut state = State::default();
        state.set(wide, None);
        let test = Comparison {
            name: INT_EQUAL,
            key: wide,
            version: 1,
            number: 5,
            subject_first: true,
            moved: false,
        };
        assert_eq!(compared(&mut state, &test, true), Err(TOO_WIDE));
    }

    fn graph_of(ops: Vec<ouro_sleigh::pcode::PcodeOp>, successors: &[(u64, u64)]) -> Graph {
        let mut told = vec![((0x40, 0), ops, successors.to_vec())];
        told.push(crate::graph::tests::bare((0x40, 3), &[]));
        told.push(crate::graph::tests::bare((0x48, 0), &[]));
        told.push(crate::graph::tests::bare((0x60, 0), &[]));
        Graph::new(told, (0x40, 0)).expect("a graph")
    }

    /// The state past a node that sets the place to these and tests it
    /// against five.
    fn tested(graph: &Graph) -> State {
        let told = crate::testing::told();
        let mut table = crate::testing::Table::default();
        let mut state = State::default();
        state.set(place(), Some(numbers(&[1, 9], 8)));
        let mut sets = crate::testing::sets(&told, &mut table);
        sets.node(&graph.nodes[0], &state).expect("no stop")
    }

    #[test]
    fn a_branch_narrows_each_way_out_by_what_it_tested() {
        let flag = register(0x300, 1);
        let less = op(INT_LESS, Some(flag), &[register(PLACE, 1), constant(5, 1)]);
        let branch = op(CBRANCH, None, &[memory(0x60, 8), flag]);
        let graph = graph_of(vec![less, branch], &[(0x60, 0), (0x48, 0)]);
        let after = tested(&graph);
        let taken = along(&graph, &graph.nodes[0], &after, 3).expect("no stop");
        assert_eq!(taken.expect("can be").values[&place()], numbers(&[1], 8));
        let fallen = along(&graph, &graph.nodes[0], &after, 2).expect("no stop");
        assert_eq!(fallen.expect("can be").values[&place()], numbers(&[9], 8));
    }

    #[test]
    fn a_branch_inside_an_instruction_is_taken_to_the_operation_it_counts_to() {
        let flag = register(0x300, 1);
        let less = op(INT_LESS, Some(flag), &[register(PLACE, 1), constant(5, 1)]);
        // From the second operation, two on is the fourth: (0x40, 3).
        let branch = op(CBRANCH, None, &[constant(2, 4), flag]);
        let graph = graph_of(vec![less, branch], &[(0x40, 3), (0x48, 0)]);
        let after = tested(&graph);
        let taken = along(&graph, &graph.nodes[0], &after, 1).expect("no stop");
        assert_eq!(taken.expect("can be").values[&place()], numbers(&[1], 8));
        let fallen = along(&graph, &graph.nodes[0], &after, 2).expect("no stop");
        assert_eq!(fallen.expect("can be").values[&place()], numbers(&[9], 8));
    }

    #[test]
    fn an_edge_that_cannot_be_taken_carries_no_state() {
        let flag = register(0x300, 1);
        let less = op(INT_LESS, Some(flag), &[register(PLACE, 1), constant(1, 1)]);
        let branch = op(CBRANCH, None, &[memory(0x60, 8), flag]);
        let graph = graph_of(vec![less, branch], &[(0x60, 0), (0x48, 0)]);
        let after = tested(&graph);
        assert!(
            along(&graph, &graph.nodes[0], &after, 3)
                .expect("no stop")
                .is_none()
        );
        assert!(
            along(&graph, &graph.nodes[0], &after, 2)
                .expect("no stop")
                .is_some()
        );
    }

    #[test]
    fn what_is_no_branch_on_a_test_carries_the_state_as_it_is() {
        let flag = register(0x300, 1);
        let less = op(INT_LESS, Some(flag), &[register(PLACE, 1), constant(5, 1)]);
        let branch = op(CBRANCH, None, &[memory(0x60, 8), flag]);
        let carried = |ops: Vec<_>, successors: &[(u64, u64)]| {
            let graph = graph_of(ops, successors);
            let after = tested(&graph);
            let place_of = graph.nodes[0].successors[0];
            let carried = along(&graph, &graph.nodes[0], &after, place_of).expect("no stop");
            matches!(carried, Some(Cow::Borrowed(_)))
        };
        let two = [(0x60, 0), (0x48, 0)];
        // No operations, no branch at the end, one way out, three ways out, no test.
        assert!(carried(vec![], &two));
        assert!(carried(vec![branch.clone(), less.clone()], &two));
        assert!(carried(vec![less.clone(), branch.clone()], &[(0x60, 0)]));
        let three = [(0x60, 0), (0x48, 0), (0x40, 3)];
        assert!(carried(vec![less.clone(), branch.clone()], &three));
        let copy = op(COPY, Some(flag), &[register(PLACE, 1)]);
        assert!(carried(vec![copy, branch.clone()], &two));
        // With all of them it is narrowed.
        assert!(!carried(vec![less, branch], &two));
    }

    #[test]
    fn a_branch_with_no_condition_stops_the_twin() {
        let branch = op(CBRANCH, None, &[memory(0x60, 8)]);
        let graph = graph_of(vec![branch], &[(0x60, 0), (0x48, 0)]);
        let after = tested(&graph);
        assert_eq!(
            along(&graph, &graph.nodes[0], &after, 3).err(),
            Some(crate::TOO_FEW)
        );
    }
}
