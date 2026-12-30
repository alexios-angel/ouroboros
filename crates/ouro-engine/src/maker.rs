//! One function, from its bytes to its C.

use std::ops::Range;
use std::panic::{AssertUnwindSafe, catch_unwind};

use ouro_ir::{Done, Group, Layout, Upto};
use ouro_print::{Language, Names};
use ouro_tree::{Prototype, Tree, passes};

use crate::around::{Decoded, Others};
use crate::body::Body;
use crate::ground::{Found, Ground, Job, Jumps};
use crate::switches::{self, Followed};

/// The rules that are asked until nothing changes any more.
const GROUPS: [Group; 4] = [
    Group::Simplify,
    Group::KnownBits,
    Group::Mba { variables: 2 },
    Group::DoublePrec,
];

/// Why a function has no C.
#[derive(Debug, thiserror::Error)]
pub enum Refused {
    /// It could not be taken through the steps on its operations.
    #[error("{0}")]
    Stopped(#[from] ouro_ir::Stop),
    /// Its control flow could not be written as statements.
    #[error("{0}")]
    Unshaped(#[from] ouro_tree::Unshaped),
    /// A step failed on it: a fault in this program.
    #[error("a step failed, which is a fault of its own")]
    Failed,
}

/// What a first look at a function finds.
#[derive(Default)]
pub(crate) struct Look {
    /// The addresses of the functions it calls, each once.
    pub calls: Vec<u64>,
    /// Where its jumps through tables go.
    pub jumps: Jumps,
    /// Where those of the tables are that no test guards, as far as they were
    /// read: from the first entry up to where the last one starts.
    pub unguarded: Vec<Range<u64>>,
    /// The addresses in the program that it names, each once.
    pub names: Vec<u64>,
}

/// Works on one function after another. What it needs memory for it uses again
/// for the next one.
#[derive(Default)]
pub(crate) struct Maker {
    body: Body,
    tree: Tree,
    /// The C of the function at hand.
    text: String,
}

impl Maker {
    /// Look at the function at `entry` for the first time: whom does it call?
    ///
    /// A fault in looking at one function does not stop the work on the
    /// others. It then calls nobody.
    pub fn look(&mut self, entry: u64, ground: &Ground<'_>) -> Look {
        let looked = catch_unwind(AssertUnwindSafe(|| self.look_at(entry, ground)));
        looked.unwrap_or_default()
    }

    fn look_at(&mut self, entry: u64, ground: &Ground<'_>) -> Look {
        let Followed { jumps, unguarded } = switches::follow(entry, ground, &mut self.body);
        let mut calls = self.body.calls.clone();
        calls.sort_unstable();
        calls.dedup();
        Look {
            calls,
            jumps,
            unguarded,
            names: self.body.names(ground),
        }
    }

    /// Decompile a function: give what those that call it have to know, and
    /// its C.
    pub fn make(&mut self, job: Job<'_>) -> (Found, Result<&str, Refused>) {
        let mut found = Found {
            returns: true,
            ..Found::default()
        };
        let made = catch_unwind(AssertUnwindSafe(|| self.take_through(job, &mut found)));
        let made = made.unwrap_or(Err(Refused::Failed));
        (found, made.map(|()| self.text.as_str()))
    }

    /// Take a function through all steps.
    fn take_through(&mut self, job: Job<'_>, found: &mut Found) -> Result<(), Refused> {
        self.body.follow(job);
        found.returns = self.body.comes_back();
        let mut done = self.lift(job)?;
        found.overwrites = done.overwrites;
        let signature = found.signature.insert(done.signature.unwrap_or_default());
        done.function.forget_unread(signature)?;
        self.tree.clear();
        ouro_tree::raise(&done.function, signature, job.ground, &mut self.tree)?;
        self.tidy(job);
        found.prototype = Some(Prototype::of(&self.tree));
        self.print(job);
        Ok(())
    }

    /// Have the tree say the same as people write it.
    fn tidy(&mut self, job: Job<'_>) {
        let (tree, ground) = (&mut self.tree, job.ground);
        passes::coalesce(tree);
        passes::narrow(tree);
        passes::c_library(tree, ground);
        passes::operators(tree);
        passes::c_casts(tree, ground);
        passes::loops(tree);
        passes::c_convert(tree, job.entry, ground, Language::C);
    }

    fn lift(&self, job: Job<'_>) -> Result<Done, ouro_ir::Stop> {
        let (body, ground) = (&self.body, job.ground);
        let layout = Layout {
            entry: job.entry,
            spans: &body.spans,
        };
        let mut decoded = Decoded { job, body, next: 0 };
        let mut done = ouro_ir::lift(
            &mut decoded,
            &ground.target.machine,
            layout,
            &ground.target.conventions,
            Upto::Framed,
            &mut Others { ground, body },
        )?;
        let mut memory = |address, size| ground.constant(address, size);
        done.function.settle(&GROUPS, &mut memory)?;
        Ok(done)
    }

    /// Write the C of the tree.
    fn print(&mut self, job: Job<'_>) {
        let mut name = String::new();
        job.ground.function(job.entry, &mut name);
        self.text.clear();
        ouro_print::write_function(&self.tree, &name, job.ground, Language::C, &mut self.text);
        self.text.push('\n');
    }
}
