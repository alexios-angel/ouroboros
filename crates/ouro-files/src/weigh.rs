//! What links say in the program at hand.
//!
//! How much more often a kind of link is seen within a file than across two is
//! known from other programs. How often it is seen at all is counted here, and
//! so is how many links lead across a sure border: where that are more than
//! expected, the link says less than elsewhere.

use crate::groups::Groups;
use crate::links::{DISTANCES, Link, ROWS, SAME_SOURCE};
use crate::weights::LINKS;

/// How much is needed to change what is known from other programs.
pub(crate) const STEADY: f64 = 3.0;

/// The class of distances up to which it counts that two functions have no
/// link. Farther away that is nothing special.
const NEAR: usize = 7;

/// The most that one link says.
const MOST: f64 = 4.0;

const CELLS: usize = ROWS * DISTANCES.len();

/// The cells from here on are sure: they say the same in every program.
const SURE: usize = SAME_SOURCE * DISTANCES.len();

/// How many pairs of functions there are, for each class of distances.
pub(crate) type Pairs = [f64; DISTANCES.len()];

/// The pairs among functions that follow each other, where `share` says how
/// many of those at a distance count.
fn pairs(functions: usize, share: impl Fn(u32) -> f64) -> Pairs {
    let functions = functions as u32;
    let mut nearest = 1;
    DISTANCES.map(|most| {
        let distances = nearest..functions.min(most as u32 + 1);
        nearest = most as u32 + 1;
        let pairs = distances.map(|distance| f64::from(functions - distance) * share(distance));
        pairs.sum()
    })
}

/// The pairs that are of one file, where these files begin.
pub(crate) fn pairs_within(begins: &[bool]) -> Pairs {
    let mut sum = Pairs::default();
    for file in begins.chunk_by(|_, begins| !begins) {
        for (sum, pairs) in sum.iter_mut().zip(pairs(file.len(), |_| 1.0)) {
            *sum += pairs;
        }
    }
    sum
}

/// The pairs that are of one file where nothing is known: files have twenty
/// functions, some more and some less.
pub(crate) fn usual_pairs(functions: usize) -> Pairs {
    pairs(functions, |distance| 0.95_f64.powi(distance as i32))
}

/// What links say.
pub(crate) struct Weights {
    /// How much a link of each cell speaks for one file.
    pub links: [f32; CELLS],
    /// How much it speaks against it that two functions have no link, for each
    /// distance.
    pub missing: [f32; DISTANCES[NEAR] + 1],
}

/// How often there are links in a program.
pub(crate) struct Rates {
    /// All pairs, and those between two sure borders.
    all: Pairs,
    within: Pairs,
    /// The links of each cell, and those across a sure border.
    links: [u32; CELLS],
    across: [u32; CELLS],
}

impl Rates {
    pub fn of(links: &Groups<Link>, begins: &[bool]) -> Self {
        let mut rates = Self {
            all: pairs(begins.len(), |_| 1.0),
            within: pairs_within(begins),
            links: [0; CELLS],
            across: [0; CELLS],
        };
        let mut border = 0;
        for (place, begins) in begins.iter().enumerate() {
            border = if *begins { place } else { border };
            for link in links.at(place) {
                let is_across = usize::from(link.between) >= place - border;
                rates.links[usize::from(link.cell)] += 1;
                rates.across[usize::from(link.cell)] += u32::from(is_across);
            }
        }
        rates
    }

    /// What links say where so many pairs are of one file.
    pub fn weigh(&self, same: &Pairs) -> Weights {
        let mut weights = Weights {
            links: [0.0; CELLS],
            missing: [0.0; DISTANCES[NEAR] + 1],
        };
        weights.links[SURE..].copy_from_slice(LINKS[SAME_SOURCE..].as_flattened());
        let mut missing = Pairs::default();
        for cell in (0..SURE).filter(|cell| self.links[*cell] > 0) {
            let class = cell % DISTANCES.len();
            let share = same[class] / self.all[class];
            let says = self.says(cell, share);
            weights.links[cell] = says.clamp(-MOST, MOST) as f32;
            // How often two functions of one file have the link, less how often
            // two of different files do.
            let rate = f64::from(self.links[cell]) / self.all[class];
            let apart = (-says).exp();
            missing[class] += rate / (share + (1.0 - share) * apart) * (1.0 - apart);
        }
        for (distance, weight) in weights.missing.iter_mut().enumerate().skip(1) {
            let missing = missing[DISTANCES.partition_point(|most| *most < distance)];
            // Where most links speak for two files, to have none still does not
            // speak for one: that would hold all together that is far apart.
            *weight = missing.max(0.0) as f32;
        }
        weights
    }

    /// What a link of a cell says, where such a share of the pairs is of one
    /// file.
    fn says(&self, cell: usize, share: f64) -> f64 {
        let class = cell % DISTANCES.len();
        let told = f64::from(LINKS[cell / DISTANCES.len()][class]);
        let rate = f64::from(self.links[cell]) / self.all[class];
        let apart = rate / (share * told.exp() + 1.0 - share);
        let expected = apart * (self.all[class] - self.within[class]);
        told - ((f64::from(self.across[cell]) + STEADY) / (expected + STEADY)).ln()
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::links::{Found, OTHER_NAME, TABLE};

    const CELL: usize = TABLE * DISTANCES.len();

    const FUNCTIONS: usize = 20_000;

    /// Functions with a sure border every ten. Each is linked to the next, but
    /// for those that are left out.
    fn rates(is_left_out: fn(u32) -> bool) -> Rates {
        let mut found = Found::new(FUNCTIONS);
        for place in (1..FUNCTIONS as u32).filter(|place| !is_left_out(*place)) {
            found.join(TABLE, place - 1, place);
        }
        let begins: Vec<bool> = (0..FUNCTIONS).map(|place| place % 10 == 0).collect();
        Rates::of(&Groups::of(FUNCTIONS, found.links.iter().copied()), &begins)
    }

    /// No pair more and none less.
    fn assert_pairs(pairs: &[f64], wanted: &[f64]) {
        let apart = pairs
            .iter()
            .zip(wanted)
            .map(|(one, other)| (one - other).abs());
        assert!(apart.sum::<f64>() < 1e-6, "{pairs:?} {wanted:?}");
    }

    #[test]
    fn pairs_are_counted_by_their_distance() {
        assert_pairs(&pairs(5, |_| 1.0), &[4.0, 3.0, 2.0, 1.0, 0.0, 0.0]);
        assert_pairs(&pairs(0, |_| 1.0), &[0.0; 11]);
        let begins = [true, false, false, true, false, false, false, false];
        assert_pairs(&pairs_within(&begins), &[6.0, 4.0, 2.0, 1.0, 0.0]);
        let far: f64 = (129..=256)
            .map(|distance| 600.0 - f64::from(distance))
            .sum();
        assert_pairs(&pairs(600, |_| 1.0)[10..], &[far]);
        assert_pairs(&usual_pairs(3), &[2.0 * 0.95, 0.95 * 0.95]);
    }

    #[test]
    fn what_is_sure_says_more_than_all_else() {
        let weights = rates(|_| false).weigh(&usual_pairs(FUNCTIONS));
        let (same, other) = weights.links[SURE..].split_at(DISTANCES.len());
        let all = MOST * 20_000.0;
        assert!(same.iter().all(|says| f64::from(*says) > all));
        assert!(other.iter().all(|says| f64::from(*says) < -all));
    }

    #[test]
    fn a_link_across_sure_borders_says_less() {
        let never = rates(|place| place % 10 == 0);
        let some = rates(|place| place % 20 == 0);
        let always = rates(|_| false);
        let across = [&never, &some, &always].map(|rates| rates.across[CELL]);
        assert_eq!(across, [0, 1000, 1999]);
        let says = [never, some, always].map(|rates| rates.says(CELL, 0.9));
        let told = f64::from(LINKS[TABLE][0]);
        assert!(told < says[0] && says[0] > says[1] && says[1] > says[2]);
        // Where all neighbours have the link, it says next to nothing.
        assert!(says[2].abs() < 0.5, "{says:?}");
    }

    #[test]
    fn to_have_no_link_never_speaks_for_one_file() {
        let mut found = Found::new(FUNCTIONS);
        for place in (30..FUNCTIONS as u32).step_by(30) {
            found.join(OTHER_NAME, place - 30, place);
        }
        let links = Groups::of(FUNCTIONS, found.links.iter().copied());
        let rates = Rates::of(&links, &vec![false; FUNCTIONS]);
        let weights = rates.weigh(&usual_pairs(FUNCTIONS));
        assert!(weights.missing.iter().all(|weight| *weight == 0.0));
    }

    #[test]
    fn what_is_missing_counts_among_near_functions() {
        let usual = usual_pairs(FUNCTIONS);
        let weights = rates(|place| place % 10 == 0).weigh(&usual);
        let links = [CELL, CELL + 1].map(|cell| f64::from(weights.links[cell]));
        assert_pairs(&links, &[MOST, 0.0]);
        assert!(weights.missing[1] > 0.5, "{:?}", weights.missing);
        assert!(weights.missing[2..].iter().all(|weight| *weight == 0.0));
        // Whoever has the link anyway loses little without it.
        assert!(rates(|_| false).weigh(&usual).missing[1] < 0.5);
    }
}
