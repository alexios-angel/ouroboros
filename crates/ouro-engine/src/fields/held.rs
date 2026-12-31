//! Which addresses the registers and the stack hold at one place in a function.

use crate::acts::Past;
use crate::holders::HOLDERS;

/// No more places on the stack are followed than this.
const MOST_KEPT: usize = 64;

/// Which addresses the registers and the stack hold.
#[derive(Clone)]
pub(super) struct Held {
    pub registers: [Option<Past>; HOLDERS],
    /// What the stack keeps, by how far past its base, the lowest first.
    stack: Vec<(i32, Past)>,
}

impl Held {
    pub const fn nothing() -> Self {
        Self {
            registers: [None; HOLDERS],
            stack: Vec::new(),
        }
    }

    /// Take over what is held elsewhere.
    pub fn set_to(&mut self, other: &Self) {
        self.registers = other.registers;
        self.stack.clone_from(&other.stack);
    }

    /// Forget what is not the same on another way. Says whether there was
    /// anything to forget.
    pub fn join(&mut self, other: &Self) -> bool {
        let before = self.stack.len();
        let is_same = |kept: &(i32, Past)| other.stack.binary_search(kept).is_ok();
        self.stack.retain(is_same);
        let mut is_news = self.stack.len() < before;
        for (one, other) in self.registers.iter_mut().zip(&other.registers) {
            if one.is_some() && one != other {
                *one = None;
                is_news = true;
            }
        }
        is_news
    }

    /// Forget what the stack keeps from a place on, for so many bytes. Each
    /// address there has `word` of them.
    pub fn forget(&mut self, place: (i32, u32), word: u32) {
        let end = |start: i32, size| start.saturating_add_unsigned(size);
        let is_out = |start| start >= end(place.0, place.1) || end(start, word) <= place.0;
        self.stack.retain(|kept| is_out(kept.0));
    }

    pub fn keep(&mut self, start: i32, what: Past) {
        if self.stack.len() < MOST_KEPT {
            let at = self.stack.partition_point(|kept| kept.0 < start);
            self.stack.insert(at, (start, what));
        }
    }

    pub fn kept_at(&self, start: i32) -> Option<Past> {
        let at = self.stack.binary_search_by_key(&start, |kept| kept.0);
        Some(self.stack[at.ok()?].1)
    }
}
