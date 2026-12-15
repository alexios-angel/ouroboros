//! The variables waiting to be decided.
//!
//! The Python keeps them in a heap of (activity, variable) pairs that it never
//! cleans: a pair is skipped when it is taken out, if the variable has a value
//! or its activity has moved on. Every free variable always has one pair with
//! its present activity, so what the Python decides is the free variable of
//! greatest activity, the lowest number among equals. [`Queue`] gives that
//! same variable, and holds each variable once.

/// In `place`: the variable is not in the heap.
const NOWHERE: u32 = u32::MAX;

/// The free variables: the one of greatest activity comes out first, the
/// lowest number among equals.
///
/// A variable's activity is zero until a conflict meets it, and most stay so.
/// Those are equals and come out by number, so no heap is kept for them:
/// `next` is at or below the lowest free one. A variable whose activity is
/// above zero comes before all of them and is in `heap`, at most once,
/// whenever it is free.
///
/// The activities and the values belong to the search, which hands them in.
#[derive(Default)]
pub(super) struct Queue {
    /// Variables of activity above zero, the first to come out at the top.
    heap: Vec<u32>,
    /// Where each variable is in `heap`, or `NOWHERE`.
    place: Vec<u32>,
    /// No free variable of zero activity has a number below this.
    next: usize,
}

impl Queue {
    /// Whether `one` comes out before `other`.
    #[inline]
    #[expect(
        clippy::float_cmp,
        reason = "equal activities are a tie, which the numbers break"
    )]
    fn before(activity: &[f64], one: u32, other: u32) -> bool {
        let (mine, theirs) = (activity[one as usize], activity[other as usize]);
        mine > theirs || (mine == theirs && one < other)
    }

    /// Put `variable` at `at` of the heap.
    #[inline]
    fn set(&mut self, at: usize, variable: u32) {
        self.heap[at] = variable;
        self.place[variable as usize] = at as u32;
    }

    /// Move the variable at `at` up to where nothing above it comes out later.
    fn up(&mut self, activity: &[f64], mut at: usize) {
        let moving = self.heap[at];
        while at > 0 {
            let parent = (at - 1) / 2;
            if !Self::before(activity, moving, self.heap[parent]) {
                break;
            }
            self.set(at, self.heap[parent]);
            at = parent;
        }
        self.set(at, moving);
    }

    /// Move the variable at `at` down to where nothing below it comes out sooner.
    fn down(&mut self, activity: &[f64], mut at: usize) {
        let moving = self.heap[at];
        let size = self.heap.len();
        loop {
            let mut child = 2 * at + 1;
            if child >= size {
                break;
            }
            if child + 1 < size && Self::before(activity, self.heap[child + 1], self.heap[child]) {
                child += 1;
            }
            if !Self::before(activity, self.heap[child], moving) {
                break;
            }
            self.set(at, self.heap[child]);
            at = child;
        }
        self.set(at, moving);
    }

    /// Start again from the free variables alone, as the Python rebuilds its heap.
    pub(super) fn refill(&mut self, activity: &[f64], value: &[i8]) {
        self.heap.clear();
        self.place.clear();
        self.place.resize(value.len(), NOWHERE);
        self.next = 1;
        for variable in 1..value.len() {
            if value[variable] == 0 && activity[variable] > 0.0 {
                self.place[variable] = self.heap.len() as u32;
                self.heap.push(variable as u32);
            }
        }
        for at in (0..self.heap.len() / 2).rev() {
            self.down(activity, at);
        }
    }

    /// `variable` is free again.
    #[inline]
    pub(super) fn put(&mut self, activity: &[f64], variable: usize) {
        if activity[variable] > 0.0 {
            if self.place[variable] == NOWHERE {
                self.heap.push(variable as u32);
                self.up(activity, self.heap.len() - 1);
            }
        } else if variable < self.next {
            self.next = variable;
        }
    }

    /// The activity of `variable` grew. It has a value then, so if it is not
    /// in the heap it is put there when it is free again.
    #[inline]
    pub(super) fn grew(&mut self, activity: &[f64], variable: usize) {
        if self.place[variable] != NOWHERE {
            self.up(activity, self.place[variable] as usize);
        }
    }

    /// The free variable to decide next, or none when the queue has run out.
    pub(super) fn take(&mut self, activity: &[f64], value: &[i8]) -> Option<usize> {
        while let Some(top) = self.pop(activity) {
            // One that was given a value while it waited is dropped here.
            if value[top] == 0 {
                return Some(top);
            }
        }
        while self.next < value.len() {
            if value[self.next] == 0 && activity[self.next] == 0.0 {
                return Some(self.next);
            }
            self.next += 1;
        }
        None
    }

    /// Take the top of the heap out.
    fn pop(&mut self, activity: &[f64]) -> Option<usize> {
        let top = *self.heap.first()?;
        let last = self.heap.pop()?;
        self.place[top as usize] = NOWHERE;
        if !self.heap.is_empty() {
            // The last takes the top's place and sinks to its own.
            self.heap[0] = last;
            self.down(activity, 0);
        }
        Some(top as usize)
    }
}

#[cfg(test)]
mod tests {
    use super::Queue;
    use crate::testing::Dice;

    /// What the queue must give: the free variable of greatest activity, the
    /// lowest number among equals. This is the rule itself, with no heap.
    fn best(activity: &[f64], value: &[i8]) -> Option<usize> {
        let free = (1..value.len()).filter(|&variable| value[variable] == 0);
        free.reduce(|best, variable| {
            if activity[variable] > activity[best] {
                variable
            } else {
                best
            }
        })
    }

    /// The search uses a queue in four ways: it takes the next variable and
    /// gives it a value, gives a value to one that is waiting, raises the
    /// activity of one that has a value, and frees one. Whatever the order of
    /// those, what comes out is what the rule says.
    #[test]
    fn what_comes_out_is_the_free_variable_of_greatest_activity() {
        const VARIABLES: usize = 12;
        for seed in 1..=20 {
            let mut dice = Dice::new(seed);
            let mut activity = vec![0.0; VARIABLES + 1];
            let mut value = vec![0_i8; VARIABLES + 1];
            let mut queue = Queue::default();
            queue.refill(&activity, &value);
            let mut taken = 0;
            for step in 0..2000 {
                let variable = 1 + dice.roll(VARIABLES);
                match dice.roll(4) {
                    0 => {
                        let expected = best(&activity, &value);
                        let got = queue.take(&activity, &value);
                        assert_eq!(got, expected, "seed {seed}, step {step}");
                        if let Some(chosen) = got {
                            value[chosen] = 1;
                            taken += 1;
                        }
                    }
                    1 => value[variable] = 1,
                    2 if value[variable] != 0 => {
                        // Whole amounts, so that equal activities are common.
                        activity[variable] += 1.0;
                        queue.grew(&activity, variable);
                    }
                    3 if value[variable] != 0 => {
                        value[variable] = 0;
                        queue.put(&activity, variable);
                    }
                    _ => {}
                }
            }
            assert!(taken > 100, "seed {seed} took only {taken} variables out");
        }
    }

    #[test]
    fn a_queue_filled_again_holds_the_free_variables_alone() {
        let activity = [0.0, 3.0, 0.0, 5.0, 5.0, 0.0];
        let mut value = [0_i8, 0, 0, 1, 0, 0];
        let mut queue = Queue::default();
        queue.refill(&activity, &value);
        let mut out = Vec::new();
        while let Some(variable) = queue.take(&activity, &value) {
            out.push(variable);
            value[variable] = 1;
        }
        assert_eq!(out, [4, 1, 2, 5]);
    }
}
