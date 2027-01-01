//! All functions of a program, on all cores.
//!
//! First every function is looked at once, to see whom it calls. Then each is
//! decompiled after those it calls, so that a call has what its callee takes.

use std::cell::RefCell;
use std::path::Path;
use std::time::{Duration, Instant};
use std::{fmt, io};

use ouro_program::Program;
use ouro_tree::Tree;
use rayon::prelude::*;

use crate::calls::Calls;
use crate::ground::{Ground, Jumps};
use crate::known::{Memory, Surveyed};
use crate::limits::{Limits, Room};
use crate::maker::{Maker, Refused};
use crate::order::Order;
use crate::project::{Draft, Project, Written};
use crate::survey::{Looks, survey};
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
    /// The structures that it has, each with an empty line after it.
    pub structures: &'a str,
    /// Its C, or why it has none.
    pub text: Result<&'a str, Refused>,
    /// What its C was written from.
    pub tree: &'a Tree,
}

/// Who gets each function when it is done. The threads call it at the same
/// time.
pub type Taker<'a> = &'a (dyn Fn(Made<'_>) + Sync);

/// How a run went.
#[derive(Clone, Copy, Debug)]
pub struct Report {
    /// How many functions there were to decompile.
    pub functions: usize,
    /// How many call each other in a circle that had to be cut there.
    pub cut: usize,
    /// How many steps failed on a function, each a fault in this program.
    pub failed: usize,
    /// How long it took to look at all functions.
    pub looking: Duration,
    /// How long it took to decompile them.
    pub making: Duration,
}

impl fmt::Display for Report {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        write!(
            f,
            "{} functions looked at in {:.2?} and made in {:.2?}, {} of them in a circle, \
             {} steps failed",
            self.functions, self.looking, self.making, self.cut, self.failed
        )
    }
}

/// A program to decompile.
#[derive(Clone, Copy)]
pub struct Whole<'a> {
    /// The program.
    pub program: &'a Program<'a>,
    /// Its processor.
    pub target: &'a Target,
    /// Where the functions start that are wanted. What they call is decompiled
    /// too. With none named, all functions are wanted.
    pub only: &'a [u64],
    /// How many threads to use: with 0, as many as the processor has.
    pub threads: usize,
    /// How much memory and storage the run may take.
    pub limits: Limits,
}

impl Whole<'_> {
    /// Decompile the functions, and hand each to `take`. What comes out is
    /// the same with any number of threads. Only the order is not.
    ///
    /// # Errors
    ///
    /// When the system gives no threads.
    pub fn decompile(&self, take: Taker<'_>) -> Result<Report, rayon::ThreadPoolBuildError> {
        Ok(self
            .pool()?
            .install(|| self.look(|looked| looked.make(self.limits, take))))
    }

    /// Decompile the functions into a folder of source files with their
    /// headers, and hand each to `take` too.
    ///
    /// # Errors
    ///
    /// When the system gives no threads, or when something cannot be written
    /// or would take more storage than is allowed. Then the folder is left as
    /// it was.
    pub fn write_project(&self, folder: &Path, take: Taker<'_>) -> io::Result<(Report, Written)> {
        let pool = self.pool().map_err(io::Error::other)?;
        pool.install(|| {
            let most = self.limits.storage_of(self.program.size());
            let draft = Draft::new(folder, most)?;
            self.look(|looked| looked.write(draft, self.limits, take))
        })
    }

    /// The threads, each with room for the deepest function.
    fn pool(&self) -> Result<rayon::ThreadPool, rayon::ThreadPoolBuildError> {
        let pool = rayon::ThreadPoolBuilder::new().num_threads(self.threads);
        pool.stack_size(STACK).build()
    }

    /// Look at the program, and hand on what that found.
    fn look<Given>(&self, then: impl FnOnce(Looked<'_>) -> Given) -> Given {
        let began = Instant::now();
        let (ground, looks) = survey(self.program, self.target, self.only);
        Looked::of(&ground, looks, |looked| then(Looked { began, ..looked }))
    }
}

/// A program that was looked at, and what that found.
pub(crate) struct Looked<'a> {
    /// When that began.
    began: Instant,
    pub known: &'a Surveyed<'a>,
    order: Order,
    looks: Looks,
}

impl Looked<'_> {
    /// Hand on what these looks at a program found.
    pub fn of<Given>(
        ground: &Ground<'_>,
        looks: Looks,
        then: impl FnOnce(Looked<'_>) -> Given,
    ) -> Given {
        let (calls, memory) = (Calls::of(ground, &looks), Memory::of(ground));
        let order = Order::of(&calls.lists);
        then(Looked {
            began: Instant::now(),
            known: &Surveyed::of(ground, &memory, &calls, &order),
            order,
            looks,
        })
    }

    /// Decompile the functions into a folder of source files.
    fn write(
        self,
        draft: Draft<'_>,
        limits: Limits,
        take: Taker<'_>,
    ) -> io::Result<(Report, Written)> {
        let known = self.known;
        let project = Project::new(draft, known.ground, &self.looks).within(limits.memory);
        let keep = |made: Made<'_>| {
            project.keep(&made);
            take(made);
        };
        let (files, report) = rayon::join(|| project.files(), || self.make(limits, &keep));
        Ok((report, project.write(files, known)?))
    }

    /// Decompile the functions.
    pub fn make(self, limits: Limits, take: Taker<'_>) -> Report {
        let looking = self.began.elapsed();
        let looks = self.looks.into_par_iter();
        let work = Work {
            known: self.known,
            jumps: looks.map(|look| Some(look?.jumps)).collect(),
            order: self.order,
            room: Room::new(limits.memory),
            take,
        };
        work.make_all();
        Report {
            functions: work.jumps.iter().flatten().count(),
            cut: work.order.cut.len(),
            failed: self.known.ground.functions.failed(),
            looking,
            making: self.began.elapsed().saturating_sub(looking),
        }
    }
}

/// The work on all functions.
struct Work<'a> {
    known: &'a Surveyed<'a>,
    /// Where the computed jumps go, for each function that is wanted.
    jumps: Vec<Option<Jumps>>,
    order: Order,
    room: Room,
    take: Taker<'a>,
}

thread_local! {
    /// What each thread works with.
    static MAKER: RefCell<Maker> = RefCell::default();
}

impl Work<'_> {
    /// Make all functions. Those with a call that was left out of the order
    /// are made twice: the first time for what others have to know of them,
    /// and once more in the end, when it is known what they call.
    fn make_all(&self) {
        rayon::scope(|scope| {
            let first = self.order.first().into_par_iter();
            first.for_each(|index| self.make_from(index, scope));
        });
        let again = self.order.cut.par_iter();
        again.for_each(|index| self.room.with(|| self.make(*index, true)));
    }

    /// Make a function, and then those whose turn it is because of it. The
    /// first of them is made here, and the others by whoever has time.
    fn make_from<'s>(&'s self, mut index: u32, scope: &rayon::Scope<'s>) {
        loop {
            let is_last = self.order.cut.binary_search(&index).is_err();
            self.room.with(|| self.make(index, is_last));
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

    /// Make a function, and hand it on if this is the last time.
    fn make(&self, index: u32, is_last: bool) {
        let index = index as usize;
        let Some(jumps) = &self.jumps[index] else {
            return;
        };
        let ground = self.known.ground;
        let entry = ground.functions.starts()[index];
        MAKER.with_borrow_mut(|maker| {
            let (found, made) = maker.make(ground.job(entry, jumps), self.known);
            ground.functions.tell(index, found);
            let (structures, text, tree) = maker.made();
            if is_last {
                (self.take)(Made {
                    index,
                    entry,
                    structures,
                    text: made.map(|()| text),
                    tree,
                });
            }
        });
    }
}

#[cfg(test)]
mod tests {
    use std::sync::Mutex;

    use ouro_core::Opcode::{
        CBranch, Call, Copy, IntAdd, IntNotEqual, IntZExt, Load, Return, Store,
    };
    use ouro_sleigh::pcode::PcodeOp;

    use super::*;
    use crate::testing::{CODE, Folder, ground, op, put};

    /// The C of the functions of a program with these constants, whose first
    /// function and one more, 0x800 further on, have this code.
    fn decompiled(constants: &[u8], first: &[Vec<PcodeOp>], second: &[Vec<PcodeOp>]) -> String {
        let ground = ground(constants);
        put(&ground, &[(CODE, first), (CODE + 0x800, second)]);
        let texts = Mutex::new(vec![String::new(); 2]);
        let take = |made: Made<'_>| {
            assert!(
                made.tree.body.is_some(),
                "it is what the C was written from"
            );
            texts.lock().unwrap()[made.index] = made.text.unwrap().into();
        };
        whole(&ground).decompile(&take).unwrap();
        texts.into_inner().unwrap().concat()
    }

    fn whole(ground: &Ground<'static>) -> Whole<'static> {
        Whole {
            program: ground.program,
            target: ground.target,
            only: &[],
            threads: 1,
            limits: Limits::default(),
        }
    }

    fn back() -> Vec<PcodeOp> {
        vec![op(Return, "", "r0:8")]
    }

    #[test]
    fn steps_that_fail_are_reported() {
        let ground = ground(b"");
        put(&ground, &[(CODE, &[back()][..]), (CODE + 0x800, &[back()])]);
        let (ground, looks) = survey(ground.program, ground.target, &[]);
        ground.functions.step::<()>(|| panic!("a fault"));
        let report = Looked::of(&ground, looks, |looked| {
            looked.make(Limits::default(), &|_| ())
        });
        assert_eq!(report.failed, 1);
    }

    #[test]
    fn a_project_has_what_is_handed_out() {
        let ground = ground(b"");
        let call = vec![op(Call, "", "@1800:8")];
        put(
            &ground,
            &[(CODE, &[call, back()][..]), (CODE + 0x800, &[back()])],
        );
        let folder = Folder::new("whole");
        let texts = Mutex::new(Vec::new());
        let take = |made: Made<'_>| texts.lock().unwrap().push(made.text.unwrap().to_owned());
        let project = whole(&ground).write_project(folder.path(), &take).unwrap();
        assert_eq!(project.1.to_string(), "1 source files, 2 headers");
        let files = folder.files();
        let texts = texts.into_inner().unwrap();
        assert_eq!(texts.len(), 2);
        for text in texts {
            assert!(files[0].1.contains(text.trim_end()), "{files:?}");
        }
    }

    #[test]
    fn a_function_is_written_as_people_write() {
        let sum = [
            vec![op(Copy, "r0:8", "#0:8"), op(Copy, "r8:8", "#0:8")],
            vec![op(IntAdd, "r0:8", "r0:8 r8:8")],
            vec![op(IntAdd, "r8:8", "r8:8 #1:8")],
            vec![
                op(IntNotEqual, "u0:1", "r8:8 r38:8"),
                op(CBranch, "", "@1004:8 u0:1"),
            ],
            back(),
        ];
        let text = decompiled(b"", &sum, &[back()]);
        let wanted = "\
uint64_t FUN_00001000(uint64_t param_1)
{
    uint64_t local_1;
    uint64_t local_2;

    local_1 = 0;
    local_2 = 0;
    do {
        local_1 += local_2;
        local_2++;
    } while (local_2 != param_1);
    return local_1;
}
";
        assert!(text.starts_with(wanted), "{text}");
    }

    #[test]
    fn a_result_that_nobody_reads_is_none() {
        let call = vec![op(Call, "", "@1800:8")];
        let nought = vec![op(Copy, "r0:8", "#0:8")];
        // One byte is new, and the others are of something else.
        let partly = [
            vec![op(Load, "r0:8", "#3:4 r38:8")],
            vec![op(Copy, "r0:1", "#5:1")],
            back(),
        ];
        let text = decompiled(b"", &[call.clone(), nought, back()], &partly);
        assert!(text.contains("void FUN_00001800("), "{text}");
        let text = decompiled(b"", &[call, back()], &partly);
        assert!(text.contains("uint64_t FUN_00001800("), "{text}");
    }

    #[test]
    fn a_result_can_take_two_registers() {
        let first = [
            vec![op(Call, "", "@1800:8")],
            vec![op(IntAdd, "r0:8", "r0:8 r10:8")],
            back(),
        ];
        let second = [
            vec![op(Copy, "r0:8", "r38:8"), op(Copy, "r10:8", "r30:8")],
            back(),
        ];
        let text = decompiled(b"", &first, &second);
        assert!(text.contains("uint128_t FUN_00001800("), "{text}");
    }

    #[test]
    fn half_of_a_result_may_be_an_address() {
        // The first call is there for both halves, the other for one of them.
        let call = vec![op(Call, "", "@1800:8")];
        let both = vec![op(IntAdd, "r18:8", "r0:8 r10:8")];
        let half = vec![
            op(Load, "u0:4", "#3:4 r0:8"),
            op(IntAdd, "u8:8", "r0:8 #4:8"),
            op(Load, "u10:4", "#3:4 u8:8"),
            op(IntAdd, "u18:4", "u0:4 u10:4"),
            op(IntZExt, "u20:8", "u18:4"),
            op(IntAdd, "r0:8", "r18:8 u20:8"),
        ];
        let second = [
            vec![op(Copy, "r0:8", "r38:8"), op(Copy, "r10:8", "r30:8")],
            back(),
        ];
        let text = decompiled(b"", &[call.clone(), both, call, half, back()], &second);
        assert!(text.contains("    uint32_t *local_"), "{text}");
    }

    #[test]
    fn a_text_asks_for_the_arguments_after_it() {
        let first = [
            vec![op(Copy, "r38:8", "#2000:8"), op(Copy, "r30:8", "#7:8")],
            vec![op(Call, "", "@1800:8")],
            back(),
        ];
        // It sees how many there are, and puts the second one into the stack.
        let second = [
            vec![op(IntNotEqual, "u0:1", "r0:1 #0:1")],
            vec![op(Store, "", "#3:8 r20:8 r30:8")],
            vec![op(Store, "", "#3:8 r38:8 #1:8")],
            back(),
        ];
        let called = |text: &[u8]| {
            let text = decompiled(text, &first, &second);
            assert!(
                text.contains(" FUN_00001800(uint64_t *param_1, ...)\n"),
                "{text}"
            );
            let call = text.lines().find(|line| line.contains("    FUN_00001800("));
            call.map(|call| call.trim().to_owned())
        };
        let wanted = "FUN_00001800((uint64_t *)\"left: %d\", (uint64_t)7);";
        assert_eq!(called(b"left: %d\0").as_deref(), Some(wanted));
        let wanted = "FUN_00001800((uint64_t *)\"nothing left\");";
        assert_eq!(called(b"nothing left\0").as_deref(), Some(wanted));
    }

    #[test]
    fn an_argument_with_a_name_stays_before_those_without() {
        // It sees how many there are, and only puts the second one into the
        // stack.
        let second = [
            vec![op(IntNotEqual, "u0:1", "r0:1 #0:1")],
            vec![op(Store, "", "#3:8 r20:8 r30:8")],
            back(),
        ];
        let first = [vec![op(Call, "", "@1800:8")], back()];
        let text = decompiled(b"", &first, &second);
        let wanted = " FUN_00001800(uint64_t param_1, ...)\n";
        assert!(text.contains(wanted), "{text}");
    }

    #[test]
    fn a_function_that_calls_itself_passes_what_it_takes() {
        // The register for a second argument is used for something else.
        let first = [
            vec![op(Load, "r30:8", "#3:4 r38:8")],
            vec![op(Copy, "r38:8", "r30:8")],
            vec![op(Call, "", "@1000:8")],
            back(),
        ];
        let text = decompiled(b"", &first, &[back()]);
        let wanted = "\
void FUN_00001000(uint64_t *param_1)
{
    FUN_00001000((uint64_t *)*param_1);
}
";
        assert!(text.contains(wanted), "{text}");
    }

    #[test]
    fn functions_in_a_circle_agree_on_what_they_take() {
        // The second hands on what it does not read itself, to one that does.
        let first = [
            vec![op(Store, "", "#3:4 r38:8 r30:8")],
            vec![op(Call, "", "@1800:8")],
            back(),
        ];
        let second = [
            vec![op(IntAdd, "r38:8", "r38:8 #8:8")],
            vec![op(Call, "", "@1000:8")],
            back(),
        ];
        let text = decompiled(b"", &first, &second);
        let wanted = "\
uint64_t FUN_00001000(uint64_t *param_1, uint64_t param_2)
{
    *param_1 = param_2;
    return FUN_00001800((uint64_t)param_1, param_2);
}

uint64_t FUN_00001800(uint64_t param_1, uint64_t param_2)
{
    return FUN_00001000((uint64_t *)(param_1 + 8), param_2);
}
";
        assert!(text.contains(wanted), "{text}");
    }

    #[test]
    fn a_function_made_twice_takes_what_its_callers_pass() {
        // It reads a second argument for nothing, so the other need not pass
        // one. But it passes two itself, as the other took two at first.
        let first = [
            vec![op(IntAdd, "r8:8", "r30:8 #1:8")],
            vec![op(Copy, "r30:8", "#7:8")],
            vec![op(Call, "", "@1800:8")],
            back(),
        ];
        let second = [vec![op(Call, "", "@1000:8")], back()];
        let text = decompiled(b"", &first, &second);
        let wanted = "\
uint64_t FUN_00001000(uint64_t param_1)
{
    return FUN_00001800(param_1, 7);
}

uint64_t FUN_00001800(uint64_t param_1, uint64_t param_2)
{
    return FUN_00001000(param_1);
}
";
        assert!(text.contains(wanted), "{text}");
    }

    #[test]
    fn what_a_callee_reaches_into_is_one_object() {
        // It passes the addresses of two places in its frame, 8 bytes apart:
        // the first call leaves the stack pointer that much higher.
        let place = vec![op(IntAdd, "r38:8", "r20:8 #ffffffffffffffe0:8")];
        let call = vec![op(Call, "", "@1800:8")];
        let first = [place.clone(), call.clone(), place, call, back()];
        let objects = |read: &str| {
            let second = [
                vec![op(IntAdd, "u0:8", "r38:8 #8:8")],
                vec![op(Load, "r0:8", read)],
                back(),
            ];
            let text = decompiled(b"", &first, &second);
            let declared = |line: &&str| line.contains(" frame_") && !line.contains('(');
            text.lines().filter(declared).count()
        };
        assert_eq!(objects("#3:4 u0:8"), 1);
        assert_eq!(objects("#3:4 r38:8"), 2);
    }

    #[test]
    fn an_address_is_written_as_what_is_there() {
        let first = [
            vec![op(Copy, "r38:8", "#2000:8")],
            vec![op(Call, "", "@1800:8")],
            back(),
        ];
        let second = [vec![op(Load, "r0:8", "#3:4 r38:8")], back()];
        let text = decompiled(b"hello\0", &first, &second);
        assert!(
            text.contains("FUN_00001800((uint64_t *)\"hello\")"),
            "{text}"
        );
    }
}
