//! One function, from its bytes to its C.

use std::ops::Range;

use ouro_ir::objects::Reference;
use ouro_ir::{Context, Done, Function, Group, Layout, Reach, Signature, Upto};
use ouro_print::{Language, Names};
use ouro_tree::{Prototype, Tree, passes};

use crate::around::{Decoded, Here, Others};
use crate::body::{Body, Refers};
use crate::ground::{Found, Ground, Job, Jumps};
use crate::known::{Nearby, Surveyed};
use crate::reach::Passed;
use crate::switches::{self, Followed};
use crate::varying::named_arguments;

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
    /// Its C would be longer than anybody can use.
    #[error("it would be longer than {} bytes", ouro_print::LONGEST)]
    TooLong,
    /// A step failed on it: a fault in this program.
    #[error("a step failed, which is a fault of its own")]
    Failed,
}

impl Refused {
    /// What stands in place of the C of the function at an address.
    #[must_use]
    pub fn instead_of(&self, entry: u64) -> String {
        format!("/* The function at {entry:#x} has no C: {self}. */\n\n")
    }
}

/// What a first look at a function finds.
#[derive(Default)]
pub(crate) struct Look {
    /// The functions it calls, and what goes to and fro between it and them.
    pub passed: Passed,
    /// Where its jumps through tables go.
    pub jumps: Jumps,
    /// Where those of the tables are that no test guards, as far as they were
    /// read: from the first entry up to where the last one starts.
    pub unguarded: Vec<Range<u64>>,
    /// The addresses in the program that it names, each once.
    pub names: Vec<Reference>,
    /// Those that are named after its calls that never come back. What stands
    /// there is real code, but not reached from the function.
    pub names_beyond: Vec<Reference>,
    /// Whether it never comes back to who called it.
    pub ends: bool,
    /// The places in memory that it calls or jumps through and that are filled
    /// when the program starts, each with the function that chooses with what.
    pub chosen: Vec<(u64, u64)>,
    /// How many arguments it takes by name, if any number may follow them.
    pub named_arguments: Option<u32>,
    /// Where its code is: see [`Body::pieces`].
    pub pieces: Vec<Range<u64>>,
}

/// Have the tree of a function say the same as people write it.
fn tidy(tree: &mut Tree, entry: u64, here: &Here<'_>) {
    passes::copies(tree, entry);
    passes::returns(tree, here);
    passes::coalesce(tree);
    passes::narrow(tree);
    passes::pointers(tree, entry, here);
    passes::c_library(tree, here);
    passes::operators(tree);
    passes::c_casts(tree, here);
    passes::loops(tree);
    passes::branches(tree, here);
    passes::guards(tree, here);
    passes::c_negatives(tree);
    passes::c_convert(tree, entry, here, Language::C);
}

/// Works on one function after another. What it needs memory for it uses again
/// for the next one.
#[derive(Default)]
pub(crate) struct Maker {
    body: Body,
    refers: Refers,
    tree: Tree,
    /// The structures of the function at hand, and its C.
    structures: String,
    text: String,
}

impl Maker {
    /// Look at the function at `entry` for the first time: whom does it call?
    ///
    /// A fault in looking at one function does not stop the work on the
    /// others. It then calls nobody.
    pub fn look(&mut self, entry: u64, ground: &Ground<'_>) -> Look {
        let looked = ground.functions.step(|| self.look_at(entry, ground));
        looked.unwrap_or_default()
    }

    fn look_at(&mut self, entry: u64, ground: &Ground<'_>) -> Look {
        let Followed { jumps, unguarded } = switches::follow(entry, ground, &mut self.body);
        let job = ground.job(entry, &jumps);
        self.body.look_beyond(job);
        let (named_arguments, mut passed) = (
            named_arguments(&self.body, job),
            Passed::of(&self.body, job),
        );
        // It reads the others only to keep them, whether there are any or not.
        passed.reads &= named_arguments.map_or(u8::MAX, |named| ((1_u32 << named) - 1) as u8);
        Look {
            passed,
            named_arguments,
            jumps,
            unguarded,
            names: self.body.names(ground),
            names_beyond: self.body.names_beyond(ground),
            ends: !self.body.comes_back() || !ground.returns_from_stub(entry),
            chosen: self.body.chosen(ground.program),
            pieces: self.body.pieces(ground.program),
        }
    }

    /// Decompile a function: give what those that call it have to know, and
    /// whether it has C.
    pub fn make(&mut self, job: Job<'_>, known: &Surveyed<'_>) -> (Found, Result<(), Refused>) {
        let mut found = Found::default();
        let functions = &job.ground.functions;
        let made = functions.step(|| self.take_through(job, known, &mut found));
        (found, made.unwrap_or(Err(Refused::Failed)))
    }

    /// The structures of the function that was made last, its C, and what that
    /// was written from.
    pub fn made(&self) -> (&str, &str, &Tree) {
        (&self.structures, &self.text, &self.tree)
    }

    /// Take a function through all steps.
    fn take_through(
        &mut self,
        job: Job<'_>,
        known: &Surveyed<'_>,
        found: &mut Found,
    ) -> Result<(), Refused> {
        self.body.follow(job);
        let mut done = self.lift(job, known)?;
        found.overwrites = done.overwrites;
        let signature = found.signature.insert(done.signature.unwrap_or_default());
        let reach = Reach {
            conventions: &job.ground.target.conventions,
            calls: &Others {
                job,
                body: &self.body,
                known,
            },
            name: job.ground.program.name_at(job.entry).unwrap_or_default(),
        };
        found.reaches = Some(reach.of(&done.function, signature)?);
        self.name(job, known, &mut done.function, signature)?;
        self.tree.clear();
        let here = Here {
            ground: job.ground,
            entry: job.entry,
            calls: &self.body.calls,
        };
        ouro_tree::raise(&done.function, signature, &here, &mut self.tree)?;
        self.tree.takes_more = job.ground.varying.contains_key(&job.entry);
        tidy(&mut self.tree, job.entry, &here);
        found.prototype = Some(Prototype::of(&self.tree));
        self.print(job)
    }

    /// Say what the addresses in a function are addresses of, and how much of
    /// what it takes and gives is used.
    fn name(
        &mut self,
        job: Job<'_>,
        known: &Surveyed<'_>,
        function: &mut Function,
        signature: &mut Signature,
    ) -> Result<(), ouro_ir::Stop> {
        function.forget_unread(signature)?;
        // Made a second time, it takes as many as those who call it were told.
        let told = job.ground.functions.found(job.entry);
        let told = told.and_then(|found| found.signature.as_ref());
        signature.params = signature.params.max(told.map_or(0, |told| told.params));
        // Those without a name are counted from behind all that have one.
        let named = job.ground.varying.get(&job.entry).copied();
        signature.params = signature.params.max(named.unwrap_or(0));
        self.body.refer(job.ground, &mut self.refers);
        let known = Nearby {
            known,
            refers: &self.refers,
            calls: &self.body.calls,
        };
        let context = Context {
            known: &known,
            conventions: &job.ground.target.conventions,
            entry: job.entry,
        };
        // Whose result is read was seen before, by the code of all functions.
        function.forget_leftover_result(&context, signature)?;
        function.name_addresses(&context, signature)
    }

    fn lift(&self, job: Job<'_>, known: &Surveyed<'_>) -> Result<Done, ouro_ir::Stop> {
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
            &mut Others { job, body, known },
        )?;
        let mut memory = |address, size| ground.constant(address, size);
        done.function.settle(&GROUPS, &mut memory)?;
        // The first look found every place that these jumps lead to.
        if done.function.go_by_addresses()? {
            done.function.settle(&GROUPS, &mut memory)?;
        }
        Ok(done)
    }

    /// Write the C of the tree.
    fn print(&mut self, job: Job<'_>) -> Result<(), Refused> {
        let mut name = String::new();
        job.ground.function(job.entry, &mut name);
        self.text.clear();
        let printer = ouro_print::Printer {
            tree: &self.tree,
            names: job.ground,
            language: Language::C,
        };
        printer.write(&name, &mut self.text);
        if self.text.len() > ouro_print::LONGEST {
            self.text = String::new();
            return Err(Refused::TooLong);
        }
        self.text.push('\n');
        self.structures.clear();
        for layout in self.tree.layouts_of(job.entry) {
            ouro_print::write_layout(&self.tree, layout, &mut self.structures);
            self.structures.push('\n');
        }
        Ok(())
    }
}

#[cfg(test)]
mod tests {
    use ouro_tree::{ExprKind, StmtKind, Ty};

    use super::*;
    use crate::testing::{CODE, ground};

    #[test]
    fn a_function_whose_c_has_no_end_has_none() {
        // 200 names of a million letters.
        let (ground, jumps, mut maker) = (ground(b""), Jumps::default(), Maker::default());
        let tree = &mut maker.tree;
        let (body, name) = (tree.block(), tree.texts.add(&"a".repeat(1 << 20)));
        for _ in 0..200 {
            let name = tree.expr(ExprKind::Name(name), Ty::INT);
            let name = tree.stmt(StmtKind::Expr(name));
            tree[body].push(name);
        }
        tree.body = Some(body);
        let made = maker.print(ground.job(CODE, &jumps));
        assert!(matches!(made, Err(Refused::TooLong)));
        assert!(maker.made().1.is_empty());
    }
}
