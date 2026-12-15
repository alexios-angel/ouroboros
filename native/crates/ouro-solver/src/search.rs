//! The last layer: the conditions blasted into clauses and searched, and the
//! values found read back.

use crate::blast::{Blaster, Node};
use crate::layout::Layout;
use crate::sat::Found;
use crate::store::Store;
use crate::words::bytes_for;
use crate::{Bits, Refused};

/// The blaster with its search, and what it keeps from one question to the next.
#[derive(Default)]
pub(crate) struct Search {
    blaster: Blaster,
    /// By node: the bits it was last built into.
    bits: Vec<Bits>,
}

impl Search {
    /// Clauses looked at by the last search.
    pub(crate) fn steps(&self) -> u64 {
        self.blaster.sat.steps()
    }

    /// Blast the conditions and search, looking at `budget` clauses at most.
    /// With values found, `model` gets those of the named unknowns, laid out
    /// as `Cheap::fits` reads them.
    pub(crate) fn run(
        &mut self,
        store: &Store,
        layout: &Layout,
        budget: u64,
        model: &mut [u8],
    ) -> Result<Found, Refused> {
        self.blast(store, layout)?;
        let found = self.blaster.sat.solve(budget);
        if found == Found::Model {
            self.read_values(store, layout, model)?;
        }
        Ok(found)
    }

    /// Build every node under the conditions, and say that each condition holds.
    fn blast(&mut self, store: &Store, layout: &Layout) -> Result<(), Refused> {
        if self.bits.len() < store.len() {
            self.bits.resize(store.len(), Bits::new());
        }
        self.blaster.reset();
        for (root, nodes) in layout.conditions() {
            for &at in nodes {
                let node = at as usize;
                let read = Node {
                    op: store.ops[node],
                    width: store.width(node),
                    args: &store.args[node],
                    value: store.values[node],
                };
                self.bits[node] = self.blaster.build(&read, &self.bits, &store.consts)?;
            }
            // A condition is one bit wide, and that bit is to be true.
            let holds = *self.bits[root].first().ok_or(Refused)?;
            self.blaster.sat.add(&[holds]);
        }
        Ok(())
    }

    /// Write the value the search found for each named unknown.
    fn read_values(&self, store: &Store, layout: &Layout, model: &mut [u8]) -> Result<(), Refused> {
        let mut rest = model;
        for &named in layout.named() {
            let node = named as usize;
            let (bytes, after) = rest
                .split_at_mut_checked(bytes_for(store.width(node)))
                .ok_or(Refused)?;
            bytes.fill(0);
            // An unknown under no condition was not built, and is zero as in the Python.
            if layout.reaches(node) {
                for (place, &bit) in self.bits[node].iter().enumerate() {
                    if self.blaster.sat.is_true(bit) {
                        bytes[place / 8] |= 1 << (place % 8);
                    }
                }
            }
            rest = after;
        }
        if rest.is_empty() {
            Ok(())
        } else {
            Err(Refused)
        }
    }
}
