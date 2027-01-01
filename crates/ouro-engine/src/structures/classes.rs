//! Whose method a function is, by the tables of virtual functions that it has to
//! do with.
//!
//! A class with virtual functions has a table with their addresses, and every
//! object of it begins with the address of that table. So whoever stands in the
//! table gets such an object, and so does whoever puts the address there: that
//! one makes an object or ends it.

use rayon::prelude::*;

use super::deeds::{Deeds, Kept};
use super::family::Family;

/// The tables of virtual functions of a program. A class has the number of its
/// table.
struct Tables {
    /// Where each begins, the lowest first.
    starts: Vec<u64>,
    /// Each function that stands in one, with the number of the table, in order.
    stands: Vec<(usize, usize)>,
}

/// Whose methods the functions of a program are.
pub(super) struct Classes {
    /// How many classes there are.
    pub count: usize,
    /// The number of the class for each function, as far as tables tell it.
    pub of: Vec<Option<usize>>,
}

impl Classes {
    pub fn told_by_tables(deeds: Deeds<'_>) -> Self {
        let tables = Tables::of(deeds);
        let functions = 0..deeds.looks.len();
        let own: Vec<_> = functions.map(|one| tables.own(one, deeds)).collect();
        let family = Family::of(tables.starts.len(), tables.said(&own, deeds));
        let of = own.into_iter().enumerate().map(|(function, own)| {
            // What stands in the tables of several classes is a method of the
            // one that they all come from.
            let mut all = tables.with(function).iter().map(|pair| pair.1);
            let first = all.next();
            let common = |one, other| family.common(one, other);
            own.or_else(|| all.try_fold(first?, common))
        });
        Self {
            count: tables.starts.len(),
            of: of.collect(),
        }
    }
}

/// Find where tables are: at what some code puts the address of somewhere, and
/// what begins with the address of a function.
fn starts(deeds: Deeds<'_>) -> Vec<u64> {
    let functions = (0..deeds.looks.len()).into_par_iter();
    let put = functions.flat_map_iter(|function| deeds.puts_anywhere(function));
    let is_table = |start: &u64| deeds.function_at(*start).is_some();
    let mut starts: Vec<u64> = put.filter(is_table).collect();
    starts.par_sort_unstable();
    starts.dedup();
    starts
}

impl Tables {
    fn of(deeds: Deeds<'_>) -> Self {
        let starts = starts(deeds);
        let mut stands = Vec::new();
        for (number, start) in starts.iter().enumerate() {
            let own = deeds.functions_from(*start).filter_map(Kept::own);
            stands.extend(own.map(|own| (own, number)));
        }
        stands.sort_unstable();
        stands.dedup();
        Self { starts, stands }
    }

    /// The tables that a function stands in.
    fn with(&self, function: usize) -> &[(usize, usize)] {
        let start = self.stands.partition_point(|pair| pair.0 < function);
        let count = self.stands[start..].partition_point(|pair| pair.0 == function);
        &self.stands[start..start + count]
    }

    /// The tables whose addresses a function puts at the start of what it gets.
    fn put_by(&self, function: usize, deeds: Deeds<'_>) -> impl Iterator<Item = usize> {
        let put = deeds.puts(function);
        put.filter_map(|start| self.starts.binary_search(&start).ok())
    }

    /// The class of what a function gets, if one table says so: the only one
    /// that it stands in, or else the last that it puts there.
    fn own(&self, function: usize, deeds: Deeds<'_>) -> Option<usize> {
        match self.with(function) {
            [] => self.put_by(function, deeds).last(),
            [only] => Some(only.1),
            _ => None,
        }
    }

    /// Which class comes from which, as each function says it. Who makes or ends
    /// an object does so with what its class comes from too: it puts that one's
    /// table there, or has its function do it.
    fn said(&self, own: &[Option<usize>], deeds: Deeds<'_>) -> Vec<(usize, usize)> {
        let all = own.iter().enumerate();
        let all = all.filter_map(|(function, own)| Some((function, (*own)?)));
        let said = all.flat_map(|(function, class)| {
            let called = deeds.handed(function).filter_map(|callee| own[callee]);
            let bases = self.put_by(function, deeds).chain(called);
            bases.map(move |base| (class, base))
        });
        said.collect()
    }
}
