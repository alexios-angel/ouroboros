//! Which fields a kind of thing has, as the functions that use it tell.

use std::cmp::Reverse;
use std::collections::BTreeMap;

use ouro_tree::{Field, Kind};
use rustc_hash::FxHashMap;

/// What is common in the program counts as much beside what was seen of one
/// kind of thing as if it had been seen this often there.
const COMMON: f64 = 64.0;

/// Where a field is, and how many bytes it has.
#[derive(Clone, Copy, PartialEq, Eq, PartialOrd, Ord, Hash, Debug)]
pub(super) struct Place {
    start: i32,
    width: u8,
}

/// How many functions use a field, and how many of them as a number with a
/// fraction.
#[derive(Clone, Copy, Default)]
struct Uses {
    all: u32,
    real: u32,
}

/// The fields of one kind of thing.
#[derive(Default)]
pub(super) struct Layout {
    fields: BTreeMap<Place, Uses>,
    /// How often any of them is used.
    uses: u32,
}

/// How large a part of all uses of fields in a program is of each.
pub(super) struct Common(FxHashMap<Place, f64>);

impl Place {
    /// What is wider than this is several fields that are moved at once.
    pub const WIDEST: u8 = 8;

    pub const fn new(start: i32, width: u8) -> Self {
        Self { start, width }
    }

    fn end(self) -> i64 {
        i64::from(self.start) + i64::from(self.width)
    }
}

impl Common {
    /// What these functions use, each for itself.
    pub fn of(all: impl Iterator<Item = Vec<(Place, bool)>>) -> Self {
        let mut parts: FxHashMap<Place, f64> = FxHashMap::default();
        for (place, _) in all.flatten() {
            *parts.entry(place).or_default() += 1.0;
        }
        let uses: f64 = parts.values().sum();
        for part in parts.values_mut() {
            *part /= uses;
        }
        Self(parts)
    }
}

impl Layout {
    /// Add what one more function uses.
    pub fn add(&mut self, fields: &[(Place, bool)]) {
        for (place, is_real) in fields {
            let uses = self.fields.entry(*place).or_default();
            uses.all += 1;
            uses.real += u32::from(*is_real);
            self.uses += 1;
        }
    }

    /// How many times as likely it is that a function uses these fields if it
    /// uses this kind of thing than if it uses any other, as a logarithm.
    ///
    /// A field is as likely as it was seen, here or anywhere. So each that was
    /// seen here speaks for this kind, the more the rarer it is elsewhere, and
    /// each that was not speaks against it, the more the more was seen of this
    /// kind.
    pub fn speaks_for(&self, fields: &[(Place, bool)], common: &Common) -> f64 {
        let likelihood = |(before, (place, _)): (u32, &(Place, bool))| {
            let seen = self.fields.get(place).map_or(0, |uses| uses.all);
            let here = 1.0 + f64::from(seen) / (COMMON * common.0[place]);
            let anywhere = 1.0 + f64::from(self.uses) / (COMMON + f64::from(before));
            (here / anywhere).ln()
        };
        (0..).zip(fields).map(likelihood).sum()
    }

    /// The fields as a structure has them. Of those that share a byte it is the
    /// one that most functions use.
    pub fn rows(&self) -> Vec<Field> {
        let fields = self.fields.iter().filter(|(place, _)| place.start >= 0);
        let mut fields: Vec<(&Place, &Uses)> = fields.collect();
        fields.sort_by_key(|(place, uses)| (Reverse(uses.all), place.width));
        let mut rows: BTreeMap<i64, (Place, Uses)> = BTreeMap::new();
        for (place, uses) in fields {
            let before = rows.range(..place.end()).next_back();
            if before.is_none_or(|(_, (row, _))| row.end() <= place.start.into()) {
                rows.insert(place.start.into(), (*place, *uses));
            }
        }
        rows.into_values().map(row).collect()
    }
}

fn row((place, uses): (Place, Uses)) -> Field {
    Field {
        place: place.start.cast_unsigned(),
        width: place.width.into(),
        kind: if 2 * uses.real > uses.all {
            Kind::Real
        } else {
            Kind::Whole
        },
        name: None,
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    /// The fields that a function uses, each as where it is and how wide.
    fn used(fields: &[(i32, u8)]) -> Vec<(Place, bool)> {
        let field = |(start, width): &(i32, u8)| (Place::new(*start, *width), false);
        fields.iter().map(field).collect()
    }

    #[test]
    fn of_fields_that_share_a_byte_the_most_used_is_one() {
        let mut layout = Layout::default();
        layout.add(&used(&[(-8, 8), (0, 8), (8, 8), (32, 8)]));
        layout.add(&used(&[(8, 4), (12, 4), (32, 4)]));
        layout.add(&used(&[(8, 4), (16, 2), (32, 4)]));
        layout.add(&[(Place::new(16, 2), true), (Place::new(24, 8), true)]);
        let rows = layout.rows().into_iter();
        let rows = rows.map(|row| (row.place, row.width, row.kind));
        let whole = |place, width| (place, width, Kind::Whole);
        let wanted = [
            whole(0, 8),
            whole(8, 4),
            whole(12, 4),
            // Half of those who use it.
            whole(16, 2),
            (24, 8, Kind::Real),
            whole(32, 4),
        ];
        assert_eq!(rows.collect::<Vec<_>>(), wanted);
    }

    #[test]
    fn a_rare_field_says_more_than_a_common_one() {
        let (rare, usual) = (used(&[(0x48, 4)]), used(&[(0, 8)]));
        let mut all = vec![usual.clone(); 200];
        all.extend([rare.clone(), rare.clone()]);
        let common = Common::of(all.into_iter());
        let mut layout = Layout::default();
        layout.add(&[rare[0], usual[0]]);
        let speaks_for = |fields: &[_]| layout.speaks_for(fields, &common);
        assert!(speaks_for(&rare) > speaks_for(&usual));
        assert!(speaks_for(&usual).abs() < 0.1, "nearly all use that one");
        // Nothing was seen of that kind yet.
        assert!(Layout::default().speaks_for(&rare, &common).abs() < 1e-9);
        let other = used(&[(0x90, 4)]);
        let common = Common::of([rare.clone(), other.clone()].into_iter());
        assert!(layout.speaks_for(&other, &common) < 0.0);
    }
}
