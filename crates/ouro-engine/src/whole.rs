//! All functions of a program, on all cores.
//!
//! First every function is looked at once, to see whom it calls. Then each is
//! decompiled after those it calls, so that a call has what its callee takes.

use std::cell::RefCell;
use std::fmt;
use std::time::{Duration, Instant};

use ouro_program::Program;
use rayon::prelude::*;
use rustc_hash::FxHashMap;

use crate::ground::{Functions, Ground, Job, Jumps};
use crate::maker::{Look, Maker, Refused};
use crate::order::{Lists, Order};
use crate::target::Target;

/// How many bytes of stack a thread has. Expressions and statements within
/// one another are gone through a call for each level, and code that was
/// obfuscated has very many. Memory is only taken for what is used.
const STACK: usize = 1 << 28;

/// The C of one function, or why it has none.
pub struct Made<'a> {
    /// The place of the function among all of the program, the lowest address
    /// first.
    pub index: usize,
    /// Where it starts.
    pub entry: u64,
    /// Its C, or why it has none.
    pub text: Result<&'a str, Refused>,
}

/// Who gets each function when it is done. The threads call it at the same
/// time.
pub type Taker<'a> = &'a (dyn Fn(Made<'_>) + Sync);

/// How a run went.
#[derive(Clone, Copy, Debug)]
pub struct Report {
    /// How many functions the program has.
    pub functions: usize,
    /// How many call each other in a circle that had to be cut there.
    pub cut: usize,
    /// How long it took to look at all functions.
    pub looking: Duration,
    /// How long it took to decompile them.
    pub making: Duration,
}

impl fmt::Display for Report {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        write!(
            f,
            "{} functions looked at in {:.2?} and made in {:.2?}, {} of them in a circle",
            self.functions, self.looking, self.making, self.cut
        )
    }
}

/// A whole program to decompile.
#[derive(Clone, Copy)]
pub struct Whole<'a> {
    /// The program.
    pub program: &'a Program<'a>,
    /// Its processor.
    pub target: &'a Target,
    /// How many threads to use: with 0, as many as the processor has.
    pub threads: usize,
}

impl Whole<'_> {
    /// Decompile every function, and hand each to `take`. What comes out is
    /// the same with any number of threads. Only the order is not.
    ///
    /// # Errors
    ///
    /// When the system gives no threads.
    pub fn decompile(&self, take: Taker<'_>) -> Result<Report, rayon::ThreadPoolBuildError> {
        let pool = rayon::ThreadPoolBuilder::new().num_threads(self.threads);
        let pool = pool.stack_size(STACK).build()?;
        Ok(pool.install(|| self.run(take)))
    }

    fn run(&self, take: Taker<'_>) -> Report {
        let began = Instant::now();
        let (ground, looks) = self.look_at_all();
        let order = Order::of(&calls_of(&ground.functions, &looks));
        let looking = began.elapsed();
        let work = Work {
            ground: &ground,
            jumps: looks.into_iter().map(|look| look.jumps).collect(),
            order,
            take,
        };
        work.make_all();
        Report {
            functions: ground.functions.starts().len(),
            cut: work.order.cut.len(),
            looking,
            making: began.elapsed().saturating_sub(looking),
        }
    }

    /// Look at each function once. What is called and was not known to be a
    /// function is one too, and is looked at after the others.
    fn look_at_all(&self) -> (Ground<'_>, Vec<Look>) {
        let known = self.program.functions().iter();
        let mut starts: Vec<u64> = known.map(|start| start.address).collect();
        let mut looks = FxHashMap::default();
        loop {
            let ground = Ground {
                program: self.program,
                target: self.target,
                functions: Functions::new(starts),
            };
            let all = ground.functions.starts();
            let fresh = all.iter().filter(|entry| !looks.contains_key(*entry));
            let found = ground.look_at(fresh.copied().collect());
            if found.is_empty() {
                let looks = all.iter().filter_map(|entry| looks.remove(entry));
                let looks = looks.collect();
                return (ground, looks);
            }
            starts = all.to_vec();
            starts.extend(ground.called_in(&found));
            looks.extend(found);
        }
    }
}

impl Ground<'_> {
    /// Look at these functions.
    fn look_at(&self, entries: Vec<u64>) -> Vec<(u64, Look)> {
        let look = |maker: &mut Maker, entry: u64| (entry, maker.look(entry, self));
        let entries = entries.into_par_iter();
        entries.map_init(Maker::default, look).collect()
    }

    /// What these functions call that is code.
    fn called_in(&self, looks: &[(u64, Look)]) -> Vec<u64> {
        let called = looks.iter().flat_map(|(_, look)| &look.calls);
        called.copied().filter(|each| self.is_code(*each)).collect()
    }
}

/// Whom each function calls, by their numbers.
fn calls_of(functions: &Functions, looks: &[Look]) -> Lists {
    let mut calls = Lists::new();
    for look in looks {
        let called = look.calls.iter().filter_map(|to| functions.index_of(*to));
        calls.push(called.map(|index| index as u32));
    }
    calls
}

/// The work on all functions.
struct Work<'a> {
    ground: &'a Ground<'a>,
    /// Where the computed jumps go, for each function.
    jumps: Vec<Jumps>,
    order: Order,
    take: Taker<'a>,
}

thread_local! {
    /// What each thread works with.
    static MAKER: RefCell<Maker> = RefCell::default();
}

impl Work<'_> {
    fn make_all(&self) {
        rayon::scope(|scope| {
            let first = self.order.first().into_par_iter();
            first.for_each(|index| self.make_from(index, scope));
        });
    }

    /// Make a function, and then those whose turn it is because of it. The
    /// first of them is made here, and the others by whoever has time.
    fn make_from<'s>(&'s self, mut index: u32, scope: &rayon::Scope<'s>) {
        loop {
            MAKER.with_borrow_mut(|maker| self.make(index as usize, maker));
            let mut ready = self.order.done(index);
            let Some(next) = ready.next() else {
                return;
            };
            for other in ready {
                scope.spawn(move |scope| self.make_from(other, scope));
            }
            index = next;
        }
    }

    fn make(&self, index: usize, maker: &mut Maker) {
        let entry = self.ground.functions.starts()[index];
        let (found, text) = maker.make(Job {
            entry,
            jumps: &self.jumps[index],
            ground: self.ground,
        });
        self.ground.functions.tell(index, found);
        (self.take)(Made { index, entry, text });
    }
}
