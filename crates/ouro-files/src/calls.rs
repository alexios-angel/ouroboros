//! Links by calls. Who takes the address of a function counts as a caller.

use crate::groups::Groups;
use crate::links::{BOTH, EARLIER, Found, LATER, TOGETHER, users_class};

/// Link each function to the nearest that call it, one on each side, those who
/// call it to each other, and those that it calls.
pub(crate) fn join(callers: &Groups<u32>, found: &mut Found) {
    for place in 0..callers.len() as u32 {
        let callers = callers.at(place as usize);
        // Whoever calls it uses it, and it has to do with itself.
        let users = callers.len() + 1;
        if (2..=30).contains(&users) {
            found.few[place as usize] += 1.0;
        }
        found.share(BOTH, users, callers.iter().copied());
        let Some(class) = users_class(users) else {
            continue;
        };
        let earlier = callers.partition_point(|caller| *caller < place);
        if let Some(caller) = callers[..earlier].last() {
            found.join(LATER + class, *caller, place);
        }
        if let Some(caller) = callers[earlier..].iter().find(|caller| **caller != place) {
            found.join(EARLIER + class, *caller, place);
        }
    }
    join_called(&callers.turned(), found);
}

/// Link the functions that the same one calls, each to the next. Who uses a
/// class or a library calls several of its functions, from wherever it is.
fn join_called(called: &Groups<u32>, found: &mut Found) {
    for caller in 0..called.len() {
        let called = called.at(caller);
        let Some(class) = users_class(called.len()) else {
            continue;
        };
        for pair in called.windows(2) {
            found.join(TOGETHER + class, pair[0], pair[1]);
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn functions_that_the_same_one_calls_are_linked() {
        // One calls three functions, and one far away calls two of them.
        let calls = [(4, 1), (6, 1), (9, 1), (9, 300), (4, 300)];
        let mut found = Found::new(301);
        join(&Groups::of(301, calls.into_iter()), &mut found);
        let together = |(.., row): &(u32, u32, usize)| (TOGETHER..TOGETHER + 5).contains(row);
        let told = found.told().into_iter().filter(together);
        let wanted = [(4, 6, TOGETHER + 1), (6, 9, TOGETHER + 1), (4, 9, TOGETHER)];
        assert_eq!(told.collect::<Vec<_>>(), wanted);
    }

    #[test]
    fn the_nearest_callers_are_linked() {
        let calls = [(5, 1), (5, 3), (5, 5), (5, 8), (5, 9)];
        let mut found = Found::new(10);
        join(&Groups::of(10, calls.into_iter()), &mut found);
        let wanted = [
            (1, 3, BOTH + 2),
            (3, 5, BOTH + 2),
            (5, 8, BOTH + 2),
            (8, 9, BOTH + 2),
            (3, 5, LATER + 2),
            (5, 8, EARLIER + 2),
        ];
        assert_eq!(found.told(), wanted);
        assert_eq!(
            found.few,
            [0.0, 1.0, 0.0, 1.0, 0.0, 2.0, 0.0, 0.0, 1.0, 1.0]
        );
    }
}
