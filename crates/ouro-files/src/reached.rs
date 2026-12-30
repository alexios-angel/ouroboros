//! How each function is reached. A file often ends with functions that only
//! its own call, and often begins with one that others call.

use crate::groups::Groups;

/// How far a caller can be to count as near.
const NEAR: u32 = 100;

/// How each function is reached, as a number below eight. The places are given
/// of those that something points to.
pub(crate) fn ways(callers: &Groups<u32>, pointed: impl Iterator<Item = u32>) -> Vec<u8> {
    let mut is_pointed = vec![false; callers.len()];
    for place in pointed {
        is_pointed[place as usize] = true;
    }
    let places = (0..).zip(is_pointed);
    let ways = places.map(|(place, is_pointed)| way(place, callers.at(place as usize), is_pointed));
    ways.collect()
}

/// How a function is reached: by nobody, by pointers alone, from near before
/// it, from near after it, from both; from far away by few, by few and from
/// near, or by many.
fn way(place: u32, callers: &[u32], is_pointed: bool) -> u8 {
    let from = callers.partition_point(|caller| caller + NEAR < place);
    let to = callers.partition_point(|caller| *caller <= place + NEAR);
    let near = &callers[from..to];
    let is_before = near.first().is_some_and(|caller| *caller < place);
    let is_after = near.last().is_some_and(|caller| *caller > place);
    match (callers.len() - near.len(), is_before, is_after) {
        (0, false, false) => u8::from(is_pointed),
        (0, true, false) => 2,
        (0, false, true) => 3,
        (0, true, true) => 4,
        (1..=3, false, false) => 5,
        (1..=3, _, _) => 6,
        _ => 7,
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn each_way_has_its_number() {
        let wanted: [(&[u32], u8); 10] = [
            (&[], 0),
            (&[500], 0),
            (&[400, 500], 2),
            (&[500, 600], 3),
            (&[499, 501], 4),
            (&[399, 601, 700], 5),
            (&[399, 499], 6),
            (&[501, 601], 6),
            (&[1, 2, 3, 4], 7),
            (&[1, 2, 499, 700, 900], 7),
        ];
        for (callers, number) in wanted {
            assert_eq!(way(500, callers, false), number, "{callers:?}");
        }
        let callers = Groups::of(3, [(2, 1)].into_iter());
        assert_eq!(ways(&callers, [1, 2].into_iter()), [0, 1, 2]);
    }
}
