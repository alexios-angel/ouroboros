//! Divides a program into files so that the evidence for them is the largest.
//!
//! A file is worth what its links say, less what speaks against it. The best
//! way to divide the functions up to some place ends with a file that begins
//! somewhere before, and what is before that is divided in the best way too.
//! So the places are gone through once, and for each it is kept what a file is
//! worth that begins there and has not ended yet.

use crate::evidence::Evidence;
use crate::links::FAR;
use crate::weigh::Weights;

/// The files that are not finished yet.
struct Open<'a> {
    evidence: &'a Evidence<'a>,
    weights: &'a Weights,
    /// Where the last sure border is.
    border: usize,
    /// What a file is worth that begins at each place, with all files before
    /// it. What all of these have in common is left out.
    worth: Vec<f64>,
    /// The best of those up to each place, and where it begins.
    best: Vec<(f64, u32)>,
    /// What is said by the links to the function so many places before.
    linked: [f64; FAR + 1],
}

impl Evidence<'_> {
    /// Whether a file begins at each place, in the best way to divide the
    /// program.
    pub fn divide(&self, weights: &Weights) -> Vec<bool> {
        let functions = self.begins.len();
        let mut open = Open {
            evidence: self,
            weights,
            border: 0,
            worth: vec![0.0; functions],
            best: vec![(0.0, 0); functions],
            linked: [0.0; FAR + 1],
        };
        // Where the last file begins when the functions up to each place are
        // divided in the best way.
        let last: Vec<u32> = (0..functions).map(|place| open.add(place)).collect();
        let mut begins = vec![false; functions];
        let mut end = functions;
        while end > 0 {
            end = last[end - 1] as usize;
            begins[end] = true;
        }
        begins
    }
}

impl Open<'_> {
    /// Go on to the next function. Gives where the last file begins in the
    /// best way to divide all functions up to this one.
    fn add(&mut self, place: usize) -> u32 {
        if self.evidence.begins[place] || place == 0 {
            // All before is settled.
            self.border = place;
            self.best[place] = (0.0, place as u32);
            return place as u32;
        }
        self.worth[place] = self.best[place - 1].0 - f64::from(self.evidence.costs[place]);
        let far = self.link(place);
        self.weigh(place, far);
        self.best[place].1
    }

    /// Add what a function says about those before it to what each file is
    /// worth. A file that begins later lacks the pairs with the functions
    /// before it.
    fn weigh(&mut self, place: usize, far: usize) {
        let mut best = self.best[place - far];
        let mut lost = 0.0;
        for begin in place - far + 1..=place {
            lost += std::mem::take(&mut self.linked[place + 1 - begin]);
            self.worth[begin] -= lost;
            if self.worth[begin] >= best.0 {
                best = (self.worth[begin], begin as u32);
            }
            self.best[begin] = best;
        }
    }

    /// Gather what a function says about each of those before it. Gives how
    /// far away the farthest of them is.
    fn link(&mut self, place: usize) -> usize {
        let within = place - self.border;
        let near = within.min(self.weights.missing.len() - 1);
        let ready = &self.evidence.ready;
        let missing = self.weights.missing[1..=near].iter();
        let before = ready[place - near..place].iter().rev();
        for ((linked, missing), before) in self.linked[1..].iter_mut().zip(missing).zip(before) {
            *linked = -f64::from(missing * ready[place] * before);
        }
        let mut far = near;
        for link in self.evidence.links.at(place) {
            let distance = usize::from(link.between) + 1;
            if distance <= within {
                self.linked[distance] += f64::from(self.weights.links[usize::from(link.cell)]);
                far = far.max(distance);
            }
        }
        far
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::groups::Groups;
    use crate::links::{Found, TABLE};
    use crate::tests::Chance;

    /// What it is worth to divide the functions so, counted pair by pair.
    fn worth(evidence: &Evidence<'_>, weights: &Weights, begins: &[bool]) -> f64 {
        let mut sum = 0.0;
        for later in 1..begins.len() {
            if begins[later] && !evidence.begins[later] {
                sum -= f64::from(evidence.costs[later]);
            }
            let first = (0..=later).rfind(|place| begins[*place] || *place == 0);
            for place in first.unwrap()..later {
                let distance = later - place;
                let missing = weights.missing.get(distance).copied().unwrap_or_default();
                let ready = evidence.ready[place] * evidence.ready[later];
                sum -= f64::from(missing * ready);
                let links = evidence.links.at(later).iter();
                let links = links.filter(|link| usize::from(link.between) + 1 == distance);
                sum += links
                    .map(|link| f64::from(weights.links[usize::from(link.cell)]))
                    .sum::<f64>();
            }
        }
        sum
    }

    /// Evidence for some functions, made up by chance.
    fn some(chance: &mut Chance, functions: u32) -> (Evidence<'static>, Weights) {
        let mut found = Found::new(functions as usize);
        for _ in 0..chance.below(12) {
            found.join(
                TABLE + chance.below(4) as usize,
                chance.below(functions),
                chance.below(functions),
            );
        }
        let mut number = |below: u32| f32::from(chance.below(below) as u8) / 8.0;
        let mut weights = Weights {
            links: [0.0; _],
            missing: [0.0; _],
        };
        weights.links.fill_with(|| number(48) - 2.0);
        weights.missing.fill_with(|| number(6));
        let evidence = Evidence {
            links: Groups::of(functions as usize, found.links.iter().copied()),
            ready: (0..functions).map(|_| number(12)).collect(),
            costs: (0..functions).map(|_| number(24) - 0.5).collect(),
            begins: (0..functions).map(|_| number(7) == 0.0).collect(),
            said: Vec::new(),
            known: Vec::new(),
        };
        (evidence, weights)
    }

    #[test]
    fn no_other_way_to_divide_is_worth_more() {
        let mut chance = Chance(7);
        for _ in 0..500 {
            let functions = 1 + chance.below(9);
            let (evidence, weights) = some(&mut chance, functions);
            let ways = (0..1_u32 << (functions - 1)).map(|way| {
                let begins = (0..functions).map(|place| place == 0 || way >> (place - 1) & 1 == 1);
                begins.collect::<Vec<bool>>()
            });
            let has_sure = |begins: &Vec<bool>| {
                evidence
                    .begins
                    .iter()
                    .zip(begins)
                    .all(|(sure, begins)| *begins || !sure)
            };
            let most = ways
                .filter(has_sure)
                .map(|begins| worth(&evidence, &weights, &begins));
            let most = most.fold(f64::MIN, f64::max);
            let best = evidence.divide(&weights);
            assert!(has_sure(&best) && best[0]);
            assert!((worth(&evidence, &weights, &best) - most).abs() < 1e-3);
        }
    }

    #[test]
    fn a_file_may_have_any_number_of_functions() {
        // Each function is linked to one far before it, but not across 2000.
        let mut found = Found::new(3000);
        for place in (60..2000).chain(2060..3000) {
            found.join(TABLE, place - 60, place);
        }
        let evidence = Evidence {
            links: Groups::of(3000, found.links.iter().copied()),
            ready: vec![1.0; 3000],
            costs: vec![1.0; 3000],
            begins: vec![false; 3000],
            said: Vec::new(),
            known: Vec::new(),
        };
        let weights = Weights {
            links: [2.0; _],
            missing: [0.01; _],
        };
        let begins = evidence.divide(&weights);
        let places = (0..3000).filter(|place| begins[*place]);
        assert_eq!(places.collect::<Vec<_>>(), [0, 2000]);
    }
}
