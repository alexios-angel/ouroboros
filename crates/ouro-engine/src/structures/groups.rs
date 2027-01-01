//! Functions that lie near one another and use the same fields.
//!
//! A compiler writes the functions of a source file one after the other, and
//! those of a class mostly stand together there. So a function that uses the
//! fields that one shortly before it uses gets the same kind of thing.

use std::f64::consts::LN_10;

use rayon::prelude::*;

use super::classes::Classes;
use super::deeds::Deeds;
use super::layout::{Common, Layout, Place};

/// No function joins one that is more than so many before it.
const REACH: usize = 4;

/// It has to be ten times as likely that a function belongs to others than that
/// it does not.
const NEEDED: f64 = LN_10;

/// Functions whose first argument points at the same kind of thing.
#[derive(Default)]
pub(super) struct Group {
    /// The numbers of the functions, the lowest first.
    pub functions: Vec<usize>,
    pub layout: Layout,
}

/// Goes through the functions of a program and puts them into groups.
struct Sweep {
    /// What each function uses of its object.
    fields: Vec<Vec<(Place, bool)>>,
    common: Common,
    groups: Vec<Group>,
    /// The groups that the functions before the one at hand are in, each with
    /// the last of them.
    near: Vec<(usize, usize)>,
}

/// The groups of a program. The first are those of its classes, by their
/// numbers.
pub(super) fn groups(deeds: Deeds<'_>, classes: &Classes) -> Vec<Group> {
    let functions = 0..deeds.looks.len();
    let fields = functions.clone().into_par_iter();
    let fields: Vec<_> = fields.map(|function| deeds.fields(function)).collect();
    let mut sweep = Sweep {
        common: Common::of(&fields),
        fields,
        groups: Vec::new(),
        near: Vec::new(),
    };
    sweep.groups.resize_with(classes.count, Group::default);
    // First all that is sure of a class, then who may belong to it.
    for (function, class) in classes.of.iter().enumerate() {
        if let Some(class) = class {
            sweep.groups[*class].layout.add(&sweep.fields[function]);
        }
    }
    for function in functions {
        sweep.near.retain(|near| function - near.0 <= REACH);
        if let Some(group) = classes.of[function].or_else(|| sweep.join(function)) {
            sweep.groups[group].functions.push(function);
            sweep.near.retain(|near| near.1 != group);
            sweep.near.push((function, group));
        }
    }
    sweep.groups
}

impl Sweep {
    /// Find the group of a function: the one near it that its fields speak for,
    /// or else a new one. None where it uses no field.
    fn join(&mut self, function: usize) -> Option<usize> {
        let fields = &self.fields[function];
        if fields.is_empty() {
            return None;
        }
        let near = self.near.iter().map(|near| {
            let layout = &self.groups[near.1].layout;
            (layout.speaks_for(fields, &self.common), near.1)
        });
        let best = near.max_by(|one, other| one.0.total_cmp(&other.0));
        let best = best.filter(|best| best.0 > NEEDED);
        let group = best.map_or(self.groups.len(), |best| best.1);
        if group == self.groups.len() {
            self.groups.push(Group::default());
        }
        self.groups[group].layout.add(fields);
        Some(group)
    }
}
