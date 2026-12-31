//! What the tests with functions made at random have in common.

use rayon::prelude::*;

/// Numbers that look random, and are the same each time.
pub struct Random(pub u64);

impl Random {
    pub fn below(&mut self, limit: u64) -> u64 {
        self.0 = self.0.wrapping_mul(0x5851_f42d_4c95_7f2d);
        self.0 = self.0.wrapping_add(0x1405_7b7e_f767_814f);
        (self.0 >> 33) % limit
    }

    pub fn place(&mut self, count: usize) -> usize {
        usize::try_from(self.below(count as u64)).unwrap()
    }
}

/// The shortest of what `wrong` has to say of the functions with these numbers.
///
/// They are 3,000, or as many as `OURO_RANDOM` says. Two mistakes were seen only
/// among a thousand times as many, which take half a minute with
/// `OURO_RANDOM=3000000 cargo test --release -p ouro-print --test shapes`.
pub fn least_wrong(wrong: impl Fn(u64) -> Option<String> + Send + Sync) -> Option<String> {
    let asked = std::env::var("OURO_RANDOM");
    let count: u64 = asked.map_or(3_000, |count| count.parse().expect("it is a number"));
    let wrong = (0..count).into_par_iter().filter_map(wrong);
    wrong.min_by(|one, other| (one.len(), one).cmp(&(other.len(), other)))
}
