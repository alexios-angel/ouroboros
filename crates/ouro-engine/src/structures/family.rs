//! Which class comes from which.

use std::cmp::Reverse;

/// No class comes from another by more steps than this.
const DEEPEST: usize = 64;

/// The classes of a program, each by its number, with the one it comes from.
pub(super) struct Family {
    parents: Vec<Option<usize>>,
    /// By how many steps each comes from one that comes from none.
    depths: Vec<usize>,
}

impl Family {
    /// What so many classes come from, where each function that has to do with
    /// two of them says that the first comes from the second. One may err, so
    /// it counts what most say.
    pub fn of(classes: usize, mut said: Vec<(usize, usize)>) -> Self {
        said.sort_unstable();
        let times = |pair: (usize, usize)| {
            said.partition_point(|one| *one <= pair) - said.partition_point(|one| *one < pair)
        };
        let is_so = |(own, base): &(usize, usize)| times((*own, *base)) > times((*base, *own));
        let mut above: Vec<(usize, usize)> = said.iter().copied().filter(is_so).collect();
        above.dedup();
        let depths = depths(classes, &above);
        let mut parents = vec![None; classes];
        for bases in above.chunk_by(|one, other| one.0 == other.0) {
            // Of all that a class comes from, the deepest is the nearest.
            let own = bases[0].0;
            let bases = bases.iter().map(|pair| pair.1);
            let bases = bases.filter(|base| depths[*base] < depths[own]);
            parents[own] = bases.max_by_key(|base| (depths[*base], Reverse(*base)));
        }
        Self { parents, depths }
    }

    /// The nearest class that two come from, or are.
    pub fn common(&self, mut one: usize, mut other: usize) -> Option<usize> {
        while one != other {
            if self.depths[one] < self.depths[other] {
                std::mem::swap(&mut one, &mut other);
            }
            one = self.parents[one]?;
        }
        Some(one)
    }
}

/// By how many steps each class comes from one that comes from none, by the
/// longest way.
fn depths(classes: usize, above: &[(usize, usize)]) -> Vec<usize> {
    let mut depths = vec![0; classes];
    for _ in 0..DEEPEST {
        let before = depths.clone();
        for (own, base) in above {
            depths[*own] = depths[*own].max(depths[*base] + 1);
        }
        if depths == before {
            break;
        }
    }
    depths
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn the_nearest_class_that_two_come_from_is_found() {
        // 1 and 2 come from 4, and 3 from 1. One function says the opposite of
        // two others.
        let said = vec![(1, 4), (4, 1), (1, 4), (2, 4), (3, 4), (3, 1)];
        let family = Family::of(5, said);
        assert_eq!(family.common(3, 1), Some(1), "3 is a 1");
        assert_eq!(family.common(2, 3), Some(4));
        assert_eq!(family.common(0, 3), None);
        assert_eq!(family.common(0, 0), Some(0));
    }

    #[test]
    fn a_circle_has_an_end() {
        let family = Family::of(3, vec![(0, 1), (1, 2), (2, 0)]);
        for (one, other) in [(0, 1), (1, 2), (2, 0)] {
            // Whatever it says, it says something.
            let _ = family.common(one, other);
        }
    }
}
