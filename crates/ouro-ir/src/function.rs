//! A function as this crate holds it: operations, values, blocks and regions
//! in flat lists, linked the way xDSL links them.
//!
//! Every list xDSL keeps is kept here in the same order, because the order is
//! part of the answer: the readers of a value, newest first; the operations of
//! a block; the blocks of a region. Each change repeats one method of
//! `xdsl/ir/core.py`, in the same order, and its comment names it.
//!
//! A function as decoded is one region of blocks. Structuring nests it: an
//! operation of structured control flow holds regions of its own, and their
//! blocks hold operations in turn.
//!
//! Nothing here is ever freed. An operation that is erased only leaves its
//! block, and what is left in a block when the work is done is the function.

use std::sync::OnceLock;

use rustc_hash::FxHashMap;

use crate::dominance::Walk;
use crate::place::Place;
use crate::repeats::Searched;

pub(crate) use due::{Due, Written};
pub(crate) use edges::Edge;
pub use ids::{BlockId, OpId, ValueId};
pub(crate) use ids::{INDEX, RegionId, TypeId, UseId};
pub(crate) use making::NewOp;
pub use parts::{Block, Op, Use, Value};
pub(crate) use parts::{Def, Operands, Region};

mod changes;
mod due;
mod edges;
mod ids;
mod links;
mod making;
mod parts;
mod placing;
mod reading;
mod spare;
#[cfg(test)]
pub(crate) mod testing;

/// One function.
#[derive(Clone)]
pub struct Function {
    /// The width of each type in bits, or -1 for one that is no plain integer.
    pub(crate) widths: Vec<i32>,
    pub(crate) ops: Vec<Op>,
    pub(crate) values: Vec<Value>,
    pub(crate) blocks: Vec<Block>,
    uses: Vec<Use>,
    /// Whether it is noted who reads each value. It is not while `direct` makes the
    /// function, and then [`Function::note_readers`] does it for all at once.
    pub(crate) knows_readers: bool,
    /// Its regions. The first is the function's own: [`RegionId::TOP`].
    pub(crate) regions: Vec<Region>,
    pub(crate) written: Written,
    /// How many operands read [`ValueId::ERASED`]. A function is only handed
    /// back while this is zero.
    pub(crate) erased_reads: usize,
    /// The plain integer type of each width met so far.
    type_of_width: FxHashMap<i32, TypeId>,
    /// How often a computation was made, or given something else to read.
    pub(crate) changes: usize,
    /// The computations that were given something else to read since the rules
    /// last heard of it. None as long as no rule was ever asked.
    pub(crate) changed: Option<Vec<OpId>>,
    /// The operations that are new or lost the last reader of a result, since
    /// dead ones were last taken out. None as long as they never were.
    pub(crate) maybe_dead: Option<Vec<OpId>>,
    /// The values among the first [`wanted`](Self::wanted) that lost a reader or are handed
    /// on elsewhere since then, and the arguments that are new.
    pub(crate) maybe_unwanted: Vec<ValueId>,
    /// How many values there were then, when something with an effect depended on each.
    pub(crate) wanted: usize,
    /// What the last search for repeats left for the next. None as long as there was
    /// none.
    pub(crate) searched: Option<Searched>,
    /// The walk over its own blocks, if one was made since a block last led elsewhere.
    pub(crate) walked: OnceLock<Walk>,
    pub(crate) due: Due,
    /// The register that is the stack pointer, where that is known. The objects
    /// of the frame are so far from what it holds as the function is entered.
    pub(crate) stack: Option<Place>,
}
