//! Where a jump through a table can go.
//!
//! The value sets of a function say what a jump's address can be. They need
//! no idea of what a table looks like.

use std::ops::Range;

use ouro_analysis::{Graph, Point, Program, Stop, ValueSets};
use ouro_core::Opcode;
use ouro_core::number::{Number, signed};
use ouro_sleigh::pcode::{CONST_SPACE, PcodeOp};

use crate::body::{Body, Row};
use crate::ground::{Ground, Job, Jumps};

/// The most ways a jump can have. One with more was not understood.
const MOST: usize = 1024;

/// Find where the computed jumps of a function go that nobody knew the targets
/// of when `body` was followed.
pub(crate) fn find(job: Job<'_>, body: &Body) -> Jumps {
    let (ground, known) = (job.ground, job.jumps);
    let nodes = Nodes { body, known }.all();
    let mut asked = ground;
    let solved = Graph::new(nodes, (job.entry, 0))
        .and_then(|graph| ValueSets::new(&ground.target.value_sets, &mut asked).solve(&graph));
    let found = solved.map(|solved| solved.jumps).unwrap_or_default();
    let mut jumps = Jumps::default();
    for (address, targets) in found {
        let targets: Vec<u64> = targets.iter().map(|target| *target as u64).collect();
        let is_known = known.contains_key(&address) || !(2..=MOST).contains(&targets.len());
        if !is_known && targets.iter().all(|target| ground.is_code(*target)) {
            jumps.insert(address, targets);
        }
    }
    jumps
}

impl Program for &Ground<'_> {
    fn fixed(&mut self, address: u64, size: u32) -> Result<Option<u128>, Stop> {
        let held = self.constant(address, size);
        Ok(held.and_then(|held| u128::try_from(held).ok()))
    }

    fn leaves_memory(&mut self, _address: u64) -> Result<bool, Stop> {
        Ok(false)
    }
}

/// A node as [`Graph::new`] takes it: its label, its operations, and the
/// labels of those that can come after it.
type Node = (Point, Vec<PcodeOp>, Vec<Point>);

/// Cuts a function into nodes: runs of operations within one instruction that
/// control goes through from the first to the last.
struct Nodes<'a> {
    body: &'a Body,
    known: &'a Jumps,
}

impl Nodes<'_> {
    fn all(&self) -> Vec<Node> {
        let mut nodes = Vec::new();
        for row in &self.body.rows {
            let cuts = cuts(self.body.ops_of(row));
            for pair in cuts.windows(2) {
                nodes.push(self.node(row, pair[0]..pair[1]));
            }
        }
        nodes
    }

    /// The node of some of an instruction's operations.
    fn node(&self, row: &Row, part: Range<usize>) -> Node {
        let label = (row.address, part.start as u64);
        let mut after = Vec::new();
        for next in self.successors(row, part.end) {
            if !after.contains(&next) {
                after.push(next);
            }
        }
        (label, self.body.ops_of(row)[part].to_vec(), after)
    }

    /// Where control can go from the operations of an instruction that end
    /// before `to`.
    fn successors(&self, row: &Row, to: usize) -> Vec<Point> {
        let ops = self.body.ops_of(row);
        let Some(last) = to.checked_sub(1).map(|index| &ops[index]) else {
            return self.within(row, to).into_iter().collect();
        };
        match last.opcode {
            Opcode::Branch => self.jumped_to(row, to).into_iter().collect(),
            Opcode::CBranch => {
                let ways = [self.jumped_to(row, to), self.within(row, to)];
                ways.into_iter().flatten().collect()
            }
            Opcode::BranchInd => {
                let targets = self.known.get(&row.address).into_iter().flatten();
                targets
                    .filter_map(|target| self.instruction(*target))
                    .collect()
            }
            Opcode::Return => Vec::new(),
            _ => self.within(row, to).into_iter().collect(),
        }
    }

    /// The instruction at an address, if the function has it.
    fn instruction(&self, address: u64) -> Option<Point> {
        self.body.index_of(address).map(|_| (address, 0))
    }

    /// Operation `index` of an instruction. Past its last one that is the
    /// instruction after it.
    fn within(&self, row: &Row, index: usize) -> Option<Point> {
        if index < self.body.ops_of(row).len() {
            return Some((row.address, index as u64));
        }
        row.falls.then(|| self.instruction(row.end())).flatten()
    }

    /// Where the jump goes that is the operation before `to`.
    fn jumped_to(&self, row: &Row, to: usize) -> Option<Point> {
        let target = self.body.ops_of(row)[to - 1].inputs.first()?;
        if target.space != CONST_SPACE {
            return self.instruction(target.offset);
        }
        let away = signed(Number::from(target.offset), target.size)?;
        self.within(row, (to - 1).checked_add_signed(away as isize)?)
    }
}

/// Where the operations of an instruction are cut: before the first, after the
/// last, after each jump, and before each that a jump goes to.
fn cuts(ops: &[PcodeOp]) -> Vec<usize> {
    use Opcode::{Branch, BranchInd, CBranch, Return};
    let mut cuts = vec![0, ops.len()];
    for (index, op) in ops.iter().enumerate() {
        if matches!(op.opcode, Branch | CBranch | BranchInd | Return) {
            cuts.push(index + 1);
        }
        if let (Branch | CBranch, Some(target)) = (op.opcode, op.inputs.first())
            && target.space == CONST_SPACE
        {
            let away = signed(Number::from(target.offset), target.size).unwrap_or(0);
            cuts.extend(index.checked_add_signed(away as isize));
        }
    }
    cuts.retain(|cut| *cut <= ops.len());
    cuts.sort_unstable();
    cuts.dedup();
    if ops.is_empty() {
        cuts.push(0);
    }
    cuts
}
