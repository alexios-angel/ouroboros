//! Links by calls. Who takes the address of a function counts as a caller.

use crate::groups::Groups;
use crate::links::{BOTH, EARLIER, Found, LATER, users_class};

/// Link each function to the nearest that call it, one on each side, and those
/// who call it to each other.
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
}

#[cfg(test)]
mod tests {
    use super::*;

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
