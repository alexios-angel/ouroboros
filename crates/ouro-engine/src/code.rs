//! What a register holds at a place in a function.

use ouro_core::number::Number;
use ouro_sleigh::pcode::Varnode;

use crate::body::Body;
use crate::ground::Job;
use crate::slice::{Piece, Ran, Slice};
use crate::way::{Passed, Ways, is_simple};

/// A place in a function: the index of an instruction, and that of the
/// operation in it that comes next.
pub(crate) type At = (usize, usize);

/// The code of a function, to ask what its registers hold.
pub(crate) struct Code<'a> {
    job: Job<'a>,
    body: &'a Body,
    ways: Ways<'a>,
}

impl<'a> Code<'a> {
    pub fn new(job: Job<'a>, body: &'a Body) -> Self {
        let ways = Ways::of(job, body);
        Self { job, body, ways }
    }

    /// What a register depends on at a place.
    pub fn slice(&self, at: At, asked: Varnode) -> Slice<'a> {
        let way = self.ways.to(at.0);
        let start = way.last().map_or(at.0, |first| first.row);
        let mut slice = self.along(&way, at, asked);
        slice.settle(|register| self.always(start, register));
        slice
    }

    /// The number that a register holds before the instruction of index `to`,
    /// if it is the same wherever control comes from.
    fn always(&self, to: usize, register: &Varnode) -> Option<Number> {
        let writers = self.ways.writers(to, register)?;
        let mut numbers = writers.iter().map(|row| self.written(*row, *register));
        let first = numbers.next()??;
        numbers.all(|number| number == Some(first)).then_some(first)
    }

    /// The number that a register holds after the instruction that wrote it.
    fn written(&self, row: usize, register: Varnode) -> Option<Number> {
        let ops = self.body.ops_of(&self.body.rows[row]);
        if !is_simple(ops) {
            return None;
        }
        let way = self.ways.to(row);
        let ran: Ran = self.along(&way, (row, ops.len()), register).run();
        ran.held.filter(|_| !ran.is_turned_away)
    }

    fn along(&self, way: &[Passed], (row, next): At, asked: Varnode) -> Slice<'a> {
        let last = Passed { row, jumps: false };
        let passed = std::iter::once(&last).chain(way);
        let pieces = passed.enumerate().map(|(away, passed)| {
            let row = &self.body.rows[passed.row];
            let ops = self.body.ops_of(row);
            Piece {
                ops: if away == 0 { &ops[..next] } else { ops },
                end: row.end(),
                jumps: passed.jumps,
            }
        });
        Slice::new(self.job.ground, pieces, asked)
    }
}
