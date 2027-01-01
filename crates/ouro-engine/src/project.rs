//! A folder of source files with their headers, as people keep a program.
//!
//! A function goes into the file that it was compiled from, as far as
//! `ouro-files` can tell. What only one file uses is `static` there, and what
//! others use stands in the header beside it.
//!
//! | Module     | What is in it                                      |
//! |------------|----------------------------------------------------|
//! | `data`     | what is in memory when the program starts          |
//! | `draft`    | the files until all of them are written            |
//! | `mentions` | what a function mentions that stands elsewhere     |
//! | `plan`     | which file has what, and which of it others use    |
//! | `needs`    | what has to stand before the functions of a file   |
//! | `structures` | where the structures of a program are defined    |
//! | `source`   | a source file and its header                       |

use std::borrow::Cow;
use std::sync::OnceLock;
use std::{fmt, io};

use lz4_flex::block::{compress_prepend_size, decompress_size_prepended};
use ouro_files::{Facts, Files};
use rayon::prelude::*;

use crate::ground::Ground;
use crate::known::Surveyed;
use crate::limits::Shelf;
use crate::maker::Look;
use crate::whole::Made;

mod data;
mod draft;
mod mentions;
mod needs;
mod plan;
mod source;
mod structures;

use data::Data;
pub(crate) use draft::Draft;
pub(crate) use draft::discard;
use mentions::Mentions;
use plan::Plan;
use source::Writer;
use structures::{COMMON, Names};

/// What every file includes: what the C uses that C itself does not have.
pub(crate) const OURO: &str = include_str!("project/ouro.h");

/// How many files were written.
#[derive(Clone, Copy, Default, PartialEq, Eq, Debug)]
pub struct Written {
    /// The source files.
    pub sources: usize,
    /// The headers, with the one that all files share.
    pub headers: usize,
}

impl fmt::Display for Written {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        write!(f, "{} source files, {} headers", self.sources, self.headers)
    }
}

/// A project that is being written.
pub(crate) struct Project<'a> {
    draft: Draft<'a>,
    ground: &'a Ground<'a>,
    /// Which function calls which other.
    calls: Vec<(u32, u32)>,
    /// Which function uses which address.
    refers: Vec<(u32, u64)>,
    /// What there is of each function that is done.
    kept: Vec<OnceLock<Kept>>,
    /// Place for the C of those that need not be packed.
    shelf: Shelf,
}

/// What there is of a function until its file is written.
pub(crate) struct Kept {
    /// The structures that it has, each with an empty line after it.
    structures: Box<str>,
    /// Its C.
    text: Text,
    /// What structures are called instead in that.
    names: Names,
    /// What stands before its body. Empty for a function that has no C.
    heading: Box<str>,
    mentions: Mentions,
}

/// The C of a function.
enum Text {
    Plain(Box<str>),
    /// That of a very large program is more than memory should hold.
    Packed(Box<[u8]>),
}

impl<'a> Project<'a> {
    pub fn new(draft: Draft<'a>, ground: &'a Ground<'a>, looks: &[Option<Look>]) -> Self {
        let index_of = |address: &u64| Some(ground.functions.index_of(*address)? as u32);
        let looks = || (0..looks.len() as u32).into_par_iter().zip(looks);
        let calls = looks().flat_map_iter(|(from, look)| {
            let calls = look.iter().flat_map(|look| &look.passed.calls);
            calls.filter_map(move |(to, _)| Some((from, index_of(to)?)))
        });
        let refers = looks().flat_map_iter(|(from, look)| {
            let names = look.iter().flat_map(|look| &look.names);
            let used = names.filter(|name| name.is_taken || name.is_reached);
            used.map(move |name| (from, name.address))
        });
        Self {
            draft,
            ground,
            calls: calls.collect(),
            refers: refers.collect(),
            kept: ground
                .functions
                .starts()
                .iter()
                .map(|_| OnceLock::new())
                .collect(),
            shelf: Shelf::within(None),
        }
    }

    /// The same where the process should hold no more memory than this.
    pub fn within(self, memory: Option<u64>) -> Self {
        let shelf = Shelf::within(memory);
        Self { shelf, ..self }
    }

    /// Find out which functions are of one source file.
    pub fn files(&self) -> Files {
        let facts = Facts {
            program: self.ground.program,
            starts: self.ground.functions.starts(),
            calls: &self.calls,
            refers: &self.refers,
        };
        facts.files()
    }

    /// Keep a function until the files are written. One that only leads to a
    /// library is the linker's work, and no source file has it.
    pub fn keep(&self, made: &Made<'_>) {
        let size = made.text.as_ref().map_or(0, |text| text.len());
        if self.ground.header(made.entry).is_some() || !self.draft.made.takes(size) {
            return;
        }
        let kept = match &made.text {
            Ok(text) => Kept {
                structures: made.structures.into(),
                text: self.text(text),
                names: Names::default(),
                heading: text.split("\n{\n").next().unwrap_or_default().into(),
                mentions: Mentions::of(made.tree, made.entry, self.ground),
            },
            Err(refused) => Kept {
                structures: Box::default(),
                text: self.text(&refused.instead_of(made.entry)),
                names: Names::default(),
                heading: Box::default(),
                mentions: Mentions::default(),
            },
        };
        // Each function is made once.
        let _ = self.kept[made.index].set(kept);
    }

    /// Keep the C of a function as it is, or packed where that takes too much.
    fn text(&self, text: &str) -> Text {
        if self.shelf.takes(text.len()) {
            Text::Plain(text.into())
        } else {
            Text::Packed(compress_prepend_size(text.as_bytes()).into())
        }
    }

    /// Write the files, once every function is done.
    pub fn write(self, files: Files, known: &Surveyed<'_>) -> io::Result<Written> {
        // If the functions alone are too much, this says so at once.
        self.draft.put("ouro.h", OURO)?;
        let kept = self.kept.into_iter().map(OnceLock::into_inner);
        let mut kept: Vec<Option<Kept>> = kept.collect();
        let structures = structures::share(&mut kept, &files, self.ground);
        let data = Data::of(known, &self.draft.made);
        let plan = Plan {
            structures,
            ..Plan::of(files, &kept, &data)
        };
        let writer = Writer {
            data: &data,
            plan: &plan,
            kept: &kept,
        };
        let common = writer.common();
        if !common.is_empty() {
            self.draft.put(COMMON, common.as_bytes())?;
        }
        let files = (0..plan.files.names.len()).into_par_iter();
        let written = files.map(|file| {
            let paths = [&plan.files.names[file], &plan.headers[file]];
            put_both(
                &self.draft,
                paths,
                [&writer.source(file), writer.header(file).as_bytes()],
            )
        });
        let written = written.try_reduce(Written::default, |one, other| Ok(one.and(other)))?;
        // What was kept is much to give back.
        let let_go = || kept.into_par_iter().for_each(drop);
        rayon::join(|| self.draft.finish(), let_go).0?;
        Ok(written.and(Written {
            sources: 0,
            headers: 1 + usize::from(!common.is_empty()),
        }))
    }
}

impl Kept {
    /// Its C.
    fn text(&self) -> Cow<'_, str> {
        self.names.put_into(self.text.read())
    }

    /// Whether it has C. One that has none has a comment that says why.
    fn has_c(&self) -> bool {
        !self.heading.is_empty()
    }
}

impl Text {
    fn read(&self) -> Cow<'_, str> {
        match self {
            Self::Plain(text) => Cow::Borrowed(text),
            Self::Packed(packed) => {
                let text = decompress_size_prepended(packed).expect("it was packed here");
                Cow::Owned(String::from_utf8(text).expect("it is C"))
            }
        }
    }
}

impl Written {
    const fn and(self, other: Self) -> Self {
        Self {
            sources: self.sources + other.sources,
            headers: self.headers + other.headers,
        }
    }
}

/// Write a source file and its header, each if there is anything in it.
fn put_both(draft: &Draft<'_>, paths: [&String; 2], texts: [&[u8]; 2]) -> io::Result<Written> {
    let each = paths.into_iter().zip(texts);
    for (path, text) in each.filter(|(_, text)| !text.is_empty()) {
        draft.put(path, text)?;
    }
    let [sources, headers] = texts.map(|text| usize::from(!text.is_empty()));
    Ok(Written { sources, headers })
}

#[cfg(test)]
mod tests {
    use ouro_core::Opcode::{Call, Copy, IntAdd, IntZExt, Load, Return, Store};
    use ouro_ir::objects::Reference;
    use ouro_program::Program;
    use ouro_sleigh::pcode::PcodeOp;
    use ouro_tree::{Callee, ExprKind, StmtKind, Tree, Ty, Type, VarName};

    use super::*;
    use crate::limits::Limits;
    use crate::reach::{Passed, Use};
    use crate::survey::survey;
    use crate::testing::{CODE, Folder, corpus, ground, op, put as put_code, relinked, unseen};
    use crate::whole::Looked;

    fn draft(folder: &Folder) -> Draft<'_> {
        Draft::new(folder.path(), u64::MAX).unwrap()
    }

    /// The files of a program with two functions, the second of which starts at
    /// 1800. Each function is of the source file that has its number.
    fn written(name: &str, code: [&[Vec<PcodeOp>]; 2], files: [&str; 2]) -> Vec<(String, String)> {
        let mut constants = b"hello\0".to_vec();
        constants.resize(0x20, 0);
        let given = ground(&constants);
        put_code(&given, &[(CODE, code[0]), (CODE + 0x800, code[1])]);
        let names = files.map(str::to_owned).to_vec();
        let of = vec![0, u32::from(files[0] != files[1])];
        divided(name, &given, Files { of, names })
    }

    /// The files of a program that is divided in this way.
    fn divided(name: &str, given: &Ground<'_>, files: Files) -> Vec<(String, String)> {
        let folder = Folder::new(name);
        let (ground, looks) = survey(given.program, given.target, given.functions.starts());
        let project = Project::new(draft(&folder), &ground, &looks);
        let written = Looked::of(&ground, looks, |looked| {
            let known = looked.known;
            looked.make(Limits::default(), &|made| project.keep(&made));
            project.write(files, known).unwrap()
        });
        let files = found(&folder);
        assert_eq!(written.sources + written.headers, files.len() + 1);
        files
    }

    /// The files in a folder, but for the one that all have.
    fn found(folder: &Folder) -> Vec<(String, String)> {
        let mut files = folder.files();
        files.retain(|(path, text)| path != "ouro.h" || text != OURO);
        files
    }

    /// The tree of a function that calls `read` and `puts` and gives this back.
    fn tree_with(kind: ExprKind) -> Tree {
        let mut tree = Tree::default();
        let body = tree.block();
        tree.body = Some(body);
        for name in ["read", "puts"] {
            let callee = Callee::Named(tree.texts.add(name));
            let call = tree.call(callee, &[], false, Ty::VOID);
            let call = tree.stmt(StmtKind::Expr(call));
            tree[body].push(call);
        }
        let is_number = matches!(kind, ExprKind::Global(_));
        let ty = if is_number {
            Ty::unsigned(64)
        } else {
            Ty::CODE
        };
        let given = tree.expr(kind, ty);
        let given = tree.stmt(StmtKind::Return(Some(given)));
        tree[body].push(given);
        tree
    }

    fn back() -> Vec<PcodeOp> {
        vec![op(Return, "", "r0:8")]
    }

    /// Calls the second function with a text.
    fn calls() -> Vec<Vec<PcodeOp>> {
        vec![
            vec![op(Copy, "r38:8", "#2000:8")],
            vec![op(Call, "", "@1800:8")],
            back(),
        ]
    }

    fn reads() -> Vec<Vec<PcodeOp>> {
        vec![vec![op(Load, "r0:8", "#3:4 r38:8")], back()]
    }

    /// Files as `written` gives them. Before the text of each stands what it is
    /// called, as `=== a.c`.
    fn files(text: &str) -> Vec<(String, String)> {
        let files = text.split("=== ").skip(1);
        let files = files.map(|file| file.split_once('\n').unwrap());
        files
            .map(|(path, text)| (path.to_owned(), text.to_owned()))
            .collect()
    }

    #[test]
    fn what_another_file_uses_stands_in_a_header() {
        // The system starts the program at the first function, so that is not
        // `static` either.
        let wanted = "\
=== a.c
#include \"ouro.h\"
#include \"a.h\"

#include \"lib/b.h\"

uint64_t FUN_00001000(void)
{
    return FUN_00001800((uint64_t *)\"hello\");
}
=== a.h
#pragma once

#include \"ouro.h\"

uint64_t FUN_00001000(void);
=== lib/b.cc
#include \"ouro.h\"
#include \"lib/b.h\"

uint64_t FUN_00001800(uint64_t *param_1)
{
    return *param_1;
}
=== lib/b.h
#pragma once

#include \"ouro.h\"

uint64_t FUN_00001800(uint64_t *param_1);
";
        let found = written("header", [&calls(), &reads()], ["a.c", "lib/b.cc"]);
        assert_eq!(found, files(wanted));
    }

    /// Reads two numbers at places of their own and gives their sum.
    fn reads_two() -> Vec<Vec<PcodeOp>> {
        vec![
            vec![
                op(IntAdd, "u10:8", "r38:8 #8:8"),
                op(Load, "u18:8", "#3:4 u10:8"),
            ],
            vec![
                op(IntAdd, "u10:8", "r38:8 #10:8"),
                op(Load, "u20:4", "#3:4 u10:8"),
                op(IntZExt, "u28:8", "u20:4"),
            ],
            vec![op(IntAdd, "r0:8", "u18:8 u28:8")],
            back(),
        ]
    }

    #[test]
    fn a_structure_stands_in_the_file_of_its_function() {
        let wanted = "\
=== a.c
#include \"ouro.h\"
#include \"a.h\"

#include \"b.h\"

uint64_t FUN_00001000(struct s_00001800_1 *param_1)
{
    return FUN_00001800(param_1);
}
=== a.h
#pragma once

#include \"ouro.h\"

struct s_00001800_1;

uint64_t FUN_00001000(struct s_00001800_1 *param_1);
=== b.c
#include \"ouro.h\"
#include \"b.h\"

uint64_t FUN_00001800(struct s_00001800_1 *param_1)
{
    return param_1->field_8 + param_1->field_10;
}
=== b.h
#pragma once

#include \"ouro.h\"

struct s_00001800_1 {
    uint8_t gap_0[8];
    uint64_t field_8;
    uint32_t field_10;
};

uint64_t FUN_00001800(struct s_00001800_1 *param_1);
";
        let calls = [vec![op(Call, "", "@1800:8")], back()];
        let found = written("structure", [&calls, &reads_two()], ["a.c", "b.c"]);
        assert_eq!(found, files(wanted));
    }

    #[test]
    fn a_structure_that_no_other_file_uses_stands_in_the_source() {
        let wanted = "\
#include \"ouro.h\"

struct s_00001800_1 {
    uint8_t gap_0[8];
    uint64_t field_8;
    uint32_t field_10;
};

static uint64_t FUN_00001800(struct s_00001800_1 *param_1)
{
    return param_1->field_8 + param_1->field_10;
}
";
        let mut found = written("private", [&[back()], &reads_two()], ["a.c", "b.c"]);
        assert_eq!(found.pop(), Some(("b.c".to_owned(), wanted.to_owned())));
    }

    #[test]
    fn a_file_includes_the_header_of_a_structure_it_uses() {
        // The first uses what the second takes only to hand it to the third.
        let sets = vec![
            op(IntAdd, "u10:8", "r38:8 #8:8"),
            op(Store, "", "#3:4 u10:8 #1:8"),
        ];
        let first = [sets, vec![op(Call, "", "@1800:8")], back()];
        let second = [vec![op(Call, "", "@1900:8")], back()];
        let given = ground(b"");
        let all = [
            (CODE, &first[..]),
            (CODE + 0x800, &second),
            (CODE + 0x900, &reads_two()),
        ];
        put_code(&given, &all);
        let files = Files {
            of: vec![0, 1, 2],
            names: ["a.c", "b.c", "c.c"].map(str::to_owned).to_vec(),
        };
        let found = divided("third", &given, files);
        let (path, text) = &found[0];
        assert_eq!(path, "a.c");
        assert!(text.contains("#include \"c.h\"\n"), "{text}");
        assert!(text.contains("param_1->field_8 = 1;"), "{text}");
    }

    #[test]
    fn a_file_has_one_structure_for_all_with_the_same_in_them() {
        let wanted = "\
#include \"ouro.h\"
#include \"a.h\"

struct s_00001000_1 {
    uint8_t gap_0[8];
    uint64_t field_8;
    uint32_t field_10;
};

uint64_t FUN_00001000(struct s_00001000_1 *param_1)
{
    return param_1->field_8 + param_1->field_10;
}

static uint64_t FUN_00001800(struct s_00001000_1 *param_1)
{
    return param_1->field_8 + param_1->field_10;
}
";
        let two = reads_two();
        let found = written("same", [&two, &two], ["a.c", "a.c"]);
        assert_eq!(found[0].1, wanted);
        // What is not the same has its own.
        let mut other = reads_two();
        other[0][0] = op(IntAdd, "u10:8", "r38:8 #18:8");
        let found = written("unlike", [&two, &other], ["a.c", "a.c"]);
        assert!(found[0].1.contains("struct s_00001800_1 {"));
    }

    #[test]
    fn what_several_files_have_stands_in_a_header_of_its_own() {
        let wanted = "\
=== a.c
#include \"ouro.h\"
#include \"a.h\"

#include \"structures.h\"

uint64_t FUN_00001000(struct s_00001000_1 *param_1)
{
    return param_1->field_8 + param_1->field_10;
}
=== a.h
#pragma once

#include \"ouro.h\"

struct s_00001000_1;

uint64_t FUN_00001000(struct s_00001000_1 *param_1);
=== b.c
#include \"ouro.h\"

#include \"structures.h\"

static uint64_t FUN_00001800(struct s_00001000_1 *param_1)
{
    return param_1->field_8 + param_1->field_10;
}
=== structures.h
#pragma once

#include \"ouro.h\"

// Structures that functions of several files have. Two things that only look
// alike may share one.

struct s_00001000_1 {
    uint8_t gap_0[8];
    uint64_t field_8;
    uint32_t field_10;
};
";
        let two = reads_two();
        let found = written("common", [&two, &two], ["a.c", "b.c"]);
        assert_eq!(found, files(wanted));
    }

    #[test]
    fn a_file_includes_the_header_for_structures_only_where_it_uses_one() {
        // The second takes a structure that leads to one like that of the third.
        // The first hands it on, and uses nothing of it.
        let none = vec![op(Copy, "r38:8", "#0:8"), op(Call, "", "@1900:8")];
        let first = [vec![op(Call, "", "@1800:8")], none, back()];
        let second = [
            vec![
                op(IntAdd, "u10:8", "r38:8 #8:8"),
                op(Load, "u18:8", "#3:4 u10:8"),
                op(IntAdd, "u20:8", "u18:8 #8:8"),
                op(Load, "u28:8", "#3:4 u20:8"),
                op(IntAdd, "u30:8", "u18:8 #10:8"),
                op(Load, "u38:4", "#3:4 u30:8"),
                op(IntZExt, "u40:8", "u38:4"),
                op(IntAdd, "r0:8", "u28:8 u40:8"),
            ],
            vec![
                op(Load, "u50:4", "#3:4 r38:8"),
                op(IntZExt, "u58:8", "u50:4"),
            ],
            vec![op(IntAdd, "r0:8", "r0:8 u58:8")],
            back(),
        ];
        let given = ground(b"");
        let all = [
            (CODE, &first[..]),
            (CODE + 0x800, &second),
            (CODE + 0x900, &reads_two()),
        ];
        put_code(&given, &all);
        let names = ["a.c", "b.c", "c.c"];
        let files = Files {
            of: vec![0, 1, 2],
            names: names.map(str::to_owned).to_vec(),
        };
        let found = divided("idle", &given, files);
        let sources = found.iter().filter(|file| names.contains(&&*file.0));
        let includes = sources.map(|file| file.1.contains("#include \"structures.h\"\n"));
        assert_eq!(
            includes.collect::<Vec<_>>(),
            [false, true, true],
            "{found:?}"
        );
    }

    #[test]
    fn what_only_its_file_uses_is_static_and_declared_before() {
        let wanted = "\
#include \"ouro.h\"
#include \"a.h\"

static uint64_t FUN_00001800(uint64_t *param_1);

uint64_t FUN_00001000(void)
{
    return FUN_00001800((uint64_t *)\"hello\");
}

static uint64_t FUN_00001800(uint64_t *param_1)
{
    return *param_1;
}
";
        let found = written("static", [&calls(), &reads()], ["a.c", "a.c"]);
        assert_eq!(found[0], ("a.c".to_owned(), wanted.to_owned()));
    }

    #[test]
    fn what_has_no_c_is_declared_all_the_same() {
        let found = written("refused", [&calls(), &[]], ["a.c", "a.c"]);
        let wanted = "\
#include \"ouro.h\"
#include \"a.h\"

uint64_t FUN_00001800(ANYTHING);

uint64_t FUN_00001000(void)
{
    return FUN_00001800((uint64_t)\"hello\");
}

/* The function at 0x1800 has no C: ";
        assert!(found[0].1.starts_with(wanted), "{}", found[0].1);
    }

    #[test]
    fn what_is_in_memory_is_defined_once() {
        let to = |place: &str| vec![op(Store, "", &format!("#3:4 #{place}:8 r38:8"))];
        let first = [to("3008"), vec![op(Call, "", "@1800:8")], back()];
        let second = [to("3008"), to("3010"), back()];
        let wanted = "\
=== a.c
#include \"ouro.h\"
#include \"a.h\"

#include \"b.h\"

void FUN_00001000(uint64_t param_1)
{
    DAT_00003008 = param_1;
    FUN_00001800(param_1);
}
=== a.h
#pragma once

#include \"ouro.h\"

void FUN_00001000(uint64_t param_1);
=== b.c
#include \"ouro.h\"
#include \"b.h\"

uint64_t DAT_00003008;
static uint64_t DAT_00003010;

void FUN_00001800(uint64_t param_1)
{
    DAT_00003008 = param_1;
    DAT_00003010 = param_1;
}
=== b.h
#pragma once

#include \"ouro.h\"

extern uint64_t DAT_00003008;

void FUN_00001800(uint64_t param_1);
";
        let found = written("data", [&first, &second], ["a.c", "b.c"]);
        assert_eq!(found, files(wanted));
    }

    /// The files of a program with this data. The first function takes the
    /// address of what is at 2000 and at 2010, and the second that of what is
    /// at 2028. Something is at 2018 too, which neither does anything with.
    fn holding(name: &str, data: [u64; 7], files: [&str; 2]) -> Vec<(String, String)> {
        let to = |place: &str, from: &str| {
            let read = format!("#3:4 #{place}:8 #{from}:8");
            vec![op(Store, "", &read)]
        };
        let first = [to("3000", "2000"), to("3008", "2010"), back()];
        let unread = vec![op(Copy, "r8:8", "#2018:8")];
        let second = [to("3010", "2028"), unread, back()];
        let bytes: Vec<u8> = data.iter().flat_map(|word| word.to_le_bytes()).collect();
        let given = ground(&bytes);
        put_code(&given, &[(CODE, &first), (CODE + 0x800, &second)]);
        let names = files.map(str::to_owned).to_vec();
        let of = vec![0, u32::from(files[0] != files[1])];
        divided(name, &given, Files { of, names })
    }

    /// The files of two functions whose data names more. Only data names what is
    /// at 2018, and that of both does. One uses what is at 2010, and the data
    /// of the other names it.
    const HELD: &str = "\
=== a.c
#include \"ouro.h\"
#include \"a.h\"

#include \"b.h\"

static const uint64_t DAT_00002000[2] = {(uint64_t)&DAT_00002010, (uint64_t)FUN_00001800};
const uint64_t DAT_00002010 = (uint64_t)DAT_00002018;
const uint8_t DAT_00002018[16] = {7, 0, 0, 0, 0, 0, 0, 0, 8};
static uint64_t DAT_00003000;
static uint64_t DAT_00003008;

void FUN_00001000(void)
{
    DAT_00003000 = (uint64_t)DAT_00002000;
    DAT_00003008 = (uint64_t)&DAT_00002010;
}
=== a.h
#pragma once

#include \"ouro.h\"

extern const uint64_t DAT_00002010;
extern const uint8_t DAT_00002018[16];

void FUN_00001000(void);
=== b.c
#include \"ouro.h\"
#include \"b.h\"

#include \"a.h\"

static const uint64_t DAT_00002028[2] = {(uint64_t)DAT_00002018, (uint64_t)&DAT_00002010};
static uint64_t DAT_00003010;

void FUN_00001800(void)
{
    DAT_00003010 = (uint64_t)DAT_00002028;
}
=== b.h
#pragma once

#include \"ouro.h\"

void FUN_00001800(void);
";

    #[test]
    fn what_data_holds_the_address_of_is_declared_before() {
        let data = [0x2010, CODE + 0x800, 0x2018, 7, 8, 0x2018, 0x2010];
        assert_eq!(holding("held", data, ["a.c", "b.c"]), files(HELD));
    }

    #[test]
    fn what_only_data_of_its_file_names_is_static() {
        let wanted = "\
#include \"ouro.h\"
#include \"a.h\"

static void FUN_00001800(void);

static const uint64_t DAT_00002010;
static const uint8_t DAT_00002018[16];

static const uint64_t DAT_00002000[2] = {(uint64_t)&DAT_00002010, (uint64_t)DAT_00002018};
static const uint64_t DAT_00002010 = (uint64_t)DAT_00002018;
static const uint8_t DAT_00002018[16] = {7, 0, 0, 0, 0, 0, 0, 0, 8};
static const uint64_t DAT_00002028[2] = {(uint64_t)FUN_00001800, (uint64_t)DAT_00002000};
";
        let data = [0x2010, 0x2018, 0x2018, 7, 8, CODE + 0x800, 0x2000];
        let found = holding("own", data, ["a.c", "a.c"]).remove(0).1;
        assert!(found.starts_with(wanted), "{found}");
    }

    /// The files that say something of `strtol`, where three functions of one
    /// file use what the loader puts there, or of two.
    fn saying(name: &str, bytes: &[u8], is_shared: bool) -> Vec<(String, String)> {
        let program = Program::read(bytes).unwrap();
        let ground = unseen(&program);
        let folder = Folder::new(name);
        let project = Project::new(draft(&folder), &ground, &[]);
        let users = ["main", "fib", "gcd"];
        let [main, ..] = keep(&project, ExprKind::Global(0x10_3FC8), users);
        let alone = if is_shared { main } else { 0 };
        write(project, apart(ground.functions.starts().len(), alone));
        let mut files = found(&folder);
        files.retain(|file| file.1.contains("strtol"));
        files
    }

    #[test]
    fn what_the_loader_copies_is_defined_nowhere() {
        // One file says it for itself, and for several a header does.
        for (is_shared, wanted) in [(false, "a.c"), (true, "a.h")] {
            let files = saying("copied", &relinked(5, 0), is_shared);
            let [(path, text)] = &files[..] else {
                panic!("{files:?}");
            };
            assert_eq!(path, wanted);
            assert!(
                text.contains("\n\nextern const uint64_t strtol;\n\n"),
                "{text}"
            );
        }
    }

    #[test]
    fn what_data_asks_a_library_for_needs_its_header() {
        let text = saying("asked", &corpus("basic.O2"), false).remove(0).1;
        assert!(text.contains("#include <stdlib.h>\n"), "{text}");
        let defined = "\nstatic const uint64_t DAT_00103fc8 = (uint64_t)&strtol;\n";
        assert!(text.contains(defined), "{text}");
    }

    /// The first test program, asking for something of this name in place of `strtol`.
    fn asking_for(name: &str, mut bytes: Vec<u8>) -> Vec<u8> {
        let old = b"\0strtol\0";
        let at = bytes.windows(8).position(|part| part == old).unwrap() + 1;
        let new = name.bytes().chain(std::iter::repeat(0)).take(6);
        bytes.splice(at..at + 6, new);
        bytes
    }

    /// The files of that program where these of its functions have other code. Each
    /// is said with its file. All the others are in `rest.c`.
    fn changed(
        name: &str,
        program: &Program<'_>,
        code: &[(&str, &str, Vec<Vec<PcodeOp>>)],
    ) -> Vec<(String, String)> {
        let given = unseen(program);
        let file_of = |start: &u64| {
            let own = code.iter().find(|one| address(program, one.1) == *start);
            own.map_or("rest.c", |one| one.0)
        };
        let mut names: Vec<&str> = code.iter().map(|one| one.0).chain(["rest.c"]).collect();
        names.dedup();
        let number = |file| names.iter().position(|name| *name == file).unwrap() as u32;
        let starts = given.functions.starts().iter();
        let files = Files {
            of: starts.map(|start| number(file_of(start))).collect(),
            names: names.iter().copied().map(str::to_owned).collect(),
        };
        let code = code.iter().map(|one| (address(program, one.1), &one.2[..]));
        put_code(&given, &code.collect::<Vec<_>>());
        divided(name, &given, files)
    }

    /// A file with the headers of the program that it includes.
    fn with_headers(files: &[(String, String)], path: &str) -> String {
        let text = |path| {
            let found = files.iter().find(|file| file.0 == path);
            found.map_or("", |file| &file.1)
        };
        let lines = text(path).lines();
        let names = lines.filter_map(|line| line.strip_prefix("#include \"")?.strip_suffix('"'));
        names.map(text).chain([text(path)]).collect()
    }

    /// Writes a number of so many bytes to a place in what the function is given.
    fn sets(given: &str, place: u64, bytes: u64) -> Vec<PcodeOp> {
        let there = op(IntAdd, "u10:8", &format!("{given}:8 #{place:x}:8"));
        vec![there, op(Store, "", &format!("#3:4 u10:8 #1:{bytes}"))]
    }

    /// The files of a program in which two structures are handed on: one with a loop of a
    /// library in it, and one that has nothing to do with the library.
    fn calling_a_library() -> Vec<(String, String)> {
        let bytes = asking_for("uv_now", corpus("basic.O2"));
        let program = Program::read(&bytes).unwrap();
        let call = |name| vec![op(Call, "", &format!("@{:x}:8", address(&program, name)))];
        let read = || {
            vec![
                op(IntAdd, "u10:8", "r38:8 #8:8"),
                op(Load, "r38:8", "#3:4 u10:8"),
            ]
        };
        let holds = |callee| vec![sets("r38", 0x10, 4), read(), call(callee), back()];
        let uses = |given, at, callee| {
            vec![
                sets(given, at, 8),
                sets(given, at + 8, 4),
                call(callee),
                back(),
            ]
        };
        let other = uses("r38", 0x18, "sum_to");
        let names = format!("#{:x}:8", address(&program, "gcd"));
        let names = vec![vec![op(Copy, "r0:8", &names)], back()];
        let code = [
            ("a.c", "main", holds("gcd")),
            ("a.c", "gcd", uses("r30", 0x28, "uv_now")),
            ("a.c", "sum_to", vec![back()]),
            ("b.c", "fib", holds("uv_now")),
            ("c.c", "classify", names),
            ("d.c", "collatz", other.clone()),
            ("e.c", "_init", other),
        ];
        changed("library", &program, &code)
    }

    #[test]
    fn only_files_that_call_a_library_need_its_header() {
        let files = calling_a_library();
        let asks = ["a.c", "b.c", "c.c", "d.c", "e.c"].map(|path| {
            let text = with_headers(&files, path);
            // No other library has to be there, whoever has `uint64_t` most often.
            let asks = text.matches("#include <").count();
            assert_eq!(asks, text.matches("#include <uv.h>").count(), "{text}");
            assert_eq!(asks > 0, text.contains("uv_"), "{text}");
            asks
        });
        assert_eq!(asks, [1, 1, 1, 0, 0]);
        // The last two know the structure all the same.
        assert!(with_headers(&files, "e.c").contains("    void *field_8;\n"));
        // Each that uses what takes a loop says that itself, and no header does. One that
        // knows nothing of the structure beside it names that first.
        let told = "uint64_t gcd(uv_loop_t *param_1, struct s_001012b0_1 *param_2);\n";
        let telling = files.iter().filter(|file| file.1.contains(told));
        let telling: Vec<&str> = telling.map(|file| &*file.0).collect();
        assert_eq!(telling, ["a.c", "c.c"]);
        let wanted = format!("#include \"a.h\"\n\nstruct s_001012b0_1;\n{told}");
        assert!(with_headers(&files, "c.c").contains(&wanted));
    }

    /// Put an address in place of the first one that stands before a number.
    fn move_to(bytes: &mut [u8], (old, next): (u64, u64), new: u64) {
        let old = [old, next].map(u64::to_le_bytes).concat();
        let at = bytes.windows(16).position(|part| part == old).unwrap();
        bytes[at..at + 8].copy_from_slice(&new.to_le_bytes());
    }

    /// The files of a program into which the loader copies a variable of a library, and
    /// the address of that. One reads the variable, one the half of it, one the address.
    fn reading_a_variable(name: &str) -> Vec<(String, String)> {
        let mut bytes = asking_for(name, relinked(5, 0));
        // It comes to where something of the program's own was.
        for size in [1, 0, 0, 0] {
            move_to(&mut bytes, (0x4010, size), 0);
        }
        move_to(&mut bytes, (0x3FC8, 4 << 32 | 5), 0x4010);
        move_to(&mut bytes, (0x4008, 0x3FD8), 0x4010);
        let program = Program::read(&bytes).unwrap();
        let read = |place, from: &str| op(Load, place, &format!("#3:4 #{from}:8"));
        let half = vec![read("u10:4", "104010"), op(IntZExt, "r0:8", "u10:4")];
        let code = [
            ("a.c", "main", vec![vec![read("r0:8", "104010")], back()]),
            ("b.c", "fib", vec![half, back()]),
            ("c.c", "gcd", vec![vec![read("r0:8", "104008")], back()]),
        ];
        changed(name, &program, &code)
    }

    #[test]
    fn what_a_library_keeps_as_data_is_declared_by_its_header() {
        // The type of the second says nothing of its header.
        for (name, header) in [("stdin", "stdio.h"), ("optarg", "unistd.h")] {
            let files = reading_a_variable(name);
            let wanted = [
                ("a.c", format!("    return (uint64_t){name};\n")),
                ("b.c", format!("    return *(uint32_t *)&{name};\n")),
                ("c.c", format!(" = (uint64_t)&{name};\n")),
            ];
            for (path, line) in wanted {
                let text = with_headers(&files, path);
                assert!(text.contains(&format!("#include <{header}>\n")), "{text}");
                assert!(text.contains(&line), "{text}");
                assert_eq!(text.matches(name).count(), 1, "{text}");
            }
        }
    }

    /// Write the files of a program of which nothing was looked at.
    fn write(project: Project<'_>, files: Files) {
        let (ground, looks) = (project.ground, files.of.iter().map(|_| None));
        let written = Looked::of(ground, looks.collect(), |looked| {
            project.write(files, looked.known)
        });
        written.unwrap();
    }

    /// Where a program has what is called so.
    fn address(program: &Program<'_>, name: &str) -> u64 {
        let found = program.names().find(|one| one.1 == name);
        found.expect(name).0
    }

    /// Keep functions as if they were made. All give the same back.
    fn keep(project: &Project<'_>, given: ExprKind, names: [&str; 3]) -> [usize; 3] {
        let (program, functions) = (project.ground.program, &project.ground.functions);
        let made = names.map(|name| functions.index_of(address(program, name)).unwrap());
        let mut tree = tree_with(given);
        let file = tree.texts.add("FILE");
        tree.types.add(Type::Struct(file));
        for index in made {
            project.keep(&Made {
                index,
                entry: functions.starts()[index],
                structures: "",
                text: Ok("FILE *f(void)\n{\n}\n\n"),
                tree: &tree,
            });
        }
        made
    }

    #[test]
    fn what_was_packed_is_read_as_it_was_written() {
        let (folder, given) = (Folder::new("packed"), ground(b""));
        let text = "int f(void)\n{\n}\n\n";
        for memory in [None, Some(1 << 10)] {
            let project = Project::new(draft(&folder), &given, &[]).within(memory);
            let kept = project.text(text);
            assert_eq!(matches!(kept, Text::Packed(_)), memory.is_some());
            assert_eq!(kept.read(), text);
        }
    }

    /// Keep a function as if it was made that gives the file whose address is in a
    /// structure of its own.
    fn keep_holder(project: &Project<'_>, name: &str) {
        let entry = address(project.ground.program, name);
        let own = format!("s_{entry:08x}_1");
        let mut tree = Tree::default();
        let types = ["FILE", &own].map(|name| {
            let name = tree.texts.add(name);
            let there = tree.types.add(Type::Struct(name));
            tree.types.pointer(there)
        });
        let param = tree.declare(VarName::Param(1), types[1]);
        tree.params.push(param);
        tree.gives = types[0];
        let text = format!("FILE *{name}(struct {own} *param_1)\n{{\n}}\n\n");
        project.keep(&Made {
            index: project.ground.functions.index_of(entry).unwrap(),
            entry,
            structures: &format!("struct {own} {{\n    void *field_0;\n}};\n\n"),
            text: Ok(&text),
            tree: &tree,
        });
    }

    #[test]
    fn the_header_for_structures_includes_no_other() {
        let bytes = corpus("basic.O2");
        let program = Program::read(&bytes).unwrap();
        let given = unseen(&program);
        let folder = Folder::new("needs");
        let project = Project::new(draft(&folder), &given, &[]);
        keep_holder(&project, "main");
        keep_holder(&project, "fib");
        let fib = given.functions.index_of(address(&program, "fib")).unwrap();
        write(project, apart(given.functions.starts().len(), fib));
        let (path, text) = found(&folder).pop().unwrap();
        assert_eq!(path, COMMON);
        let start = "#pragma once\n\n#include \"ouro.h\"\n\n//";
        assert!(text.starts_with(start), "{text}");
    }

    /// Two files, one function of so many being alone in the second.
    fn apart(count: usize, alone: usize) -> Files {
        Files {
            of: (0..count).map(|one| u32::from(one == alone)).collect(),
            names: ["a.c", "b.c"].map(str::to_owned).to_vec(),
        }
    }

    #[test]
    fn what_only_leads_to_a_library_is_not_written() {
        let bytes = corpus("basic.O2");
        let program = Program::read(&bytes).unwrap();
        let given = unseen(&program);
        let folder = Folder::new("stub");
        let project = Project::new(draft(&folder), &given, &[]);
        let taken = ExprKind::Function(address(&program, "strtol"));
        let [stub, _, other] = keep(&project, taken, ["strtol", "main", "fib"]);
        assert!(project.kept[stub].get().is_none());
        write(project, apart(given.functions.starts().len(), other));
        // The system asks for `main` and for `_start`, of which there is no C.
        let wanted = "\
=== a.c
#include \"ouro.h\"
#include \"a.h\"

#include <stdio.h>
#include <stdlib.h>
#include <unistd.h>

FILE *f(void)
{
}
=== a.h
#pragma once

#include \"ouro.h\"

#include <stdio.h>

FILE *f(void);
uint64_t _start(ANYTHING);
=== b.c
#include \"ouro.h\"

#include <stdio.h>
#include <stdlib.h>
#include <unistd.h>

static FILE *f(void)
{
}
";
        assert_eq!(found(&folder), self::files(wanted));
    }

    /// The text of a file with one function of a program that has its own copy
    /// of the C library. The function calls two of that by their names.
    fn alone(program: &Program<'_>, given: ExprKind, function: &str) -> String {
        let ground = unseen(program);
        let folder = Folder::new(&format!("alone-{function}-{given:?}").replace(['(', ')'], "-"));
        let project = Project::new(draft(&folder), &ground, &[]);
        let [_, _, other] = keep(&project, given, ["main", "gcd", function]);
        write(project, apart(ground.functions.starts().len(), other));
        found(&folder).pop().unwrap().1
    }

    #[test]
    fn a_header_that_has_a_name_of_the_program_is_not_included() {
        let bytes = corpus("basic.static");
        let program = Program::read(&bytes).unwrap();
        let at = |name| address(&program, name);
        let [read, puts] = [
            "ssize_t read(int, void *, size_t);",
            "int puts(const char *);",
        ];
        // It takes the address of `sbrk`, it is `sbrk`, or it uses `stdin`.
        for (given, function, told) in [
            (ExprKind::Function(at("sbrk")), "fib", read),
            (ExprKind::Function(at("main")), "sbrk", read),
            (ExprKind::Global(at("stdin")), "fib", puts),
        ] {
            let text = alone(&program, given, function);
            assert!(text.contains(&format!("\n\n{told}\n\n")), "{text}");
            assert_eq!(text.contains("unistd.h"), told != read, "{text}");
        }
    }

    #[test]
    fn a_function_is_of_the_file_of_what_it_uses() {
        let given = ground(b"");
        let named = |address, is_taken, is_reached| Reference {
            address,
            is_taken,
            is_reached,
            written: 0,
        };
        let look = Look {
            passed: Passed {
                calls: vec![(CODE + 0x800, Use::default()), (0x1900, Use::default())],
                ..Passed::default()
            },
            names: vec![
                named(0x2000, true, false),
                named(0x2008, false, true),
                // It only jumps there.
                named(0x2010, false, false),
            ],
            ..Look::default()
        };
        let folder = Folder::new("facts");
        let project = Project::new(draft(&folder), &given, &[None, Some(look)]);
        assert_eq!(project.calls, [(1, 1)]);
        assert_eq!(project.refers, [(1, 0x2000), (1, 0x2008)]);
    }

    #[test]
    fn what_there_is_no_place_for_is_not_kept() {
        let (folder, given) = (Folder::new("no-place"), ground(b""));
        let code = &[back()][..];
        put_code(&given, &[(CODE, code), (CODE + 0x800, code)]);
        let (ground, looks) = survey(given.program, given.target, given.functions.starts());
        let project = Project::new(Draft::new(folder.path(), 10).unwrap(), &ground, &looks);
        Looked::of(&ground, looks, |looked| {
            looked.make(Limits::default(), &|made| project.keep(&made));
        });
        assert!(project.kept.iter().all(|kept| kept.get().is_none()));
    }

    #[test]
    fn any_number_of_threads_writes_the_same() {
        // Each function calls two others, and writes to what those of other
        // files write to.
        let start = |number: u64| CODE + 0x20 * number;
        let code = (0..100_u64).map(|number| {
            let place = 0x2000 + 8 * (number % 7);
            let mut code = vec![vec![op(Store, "", &format!("#3:4 #{place:x}:8 r38:8"))]];
            let called = [2 * number + 1, 2 * number + 2].map(start);
            let called = called.into_iter().filter(|called| *called < start(100));
            code.extend(called.map(|called| vec![op(Call, "", &format!("@{called:x}:8"))]));
            code.push(back());
            (start(number), code)
        });
        let code: Vec<_> = code.collect();
        let code: Vec<_> = code
            .iter()
            .map(|(start, code)| (*start, &code[..]))
            .collect();
        let given = ground(&[0; 0x40]);
        put_code(&given, &code);
        let with = |threads: usize| {
            let pool = rayon::ThreadPoolBuilder::new().num_threads(threads);
            let files = Files {
                of: (0..100).map(|number| number % 6).collect(),
                names: (0..6).map(|number| format!("{number}.c")).collect(),
            };
            let name = format!("threads-{threads}");
            pool.build()
                .unwrap()
                .install(|| divided(&name, &given, files))
        };
        let two = with(2);
        assert_eq!(two.len(), 12, "each file has a header");
        assert_eq!(two, with(8));
    }
}
