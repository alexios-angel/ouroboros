//! Functions in SSA form raised to the tree and written as C.
//!
//! `raised.txt` holds functions of the test corpus and the C of each, which
//! is what the Python that did this work before made of them. They are few,
//! chosen so that most of what the 1,200 have in them is in one of these.
//! With `OURO_RECORD=1` set, what comes out is written there: for a change
//! that is meant to change it.

use std::collections::BTreeMap;
use std::fmt::Write as _;

use ouro_ir::{Function, Place, Signature};
use ouro_print::{Language, Names, Printer, fitting};
use ouro_tree::{Around, Called, Tree, Unshaped, Widths};

const RECORD: &str = concat!(env!("CARGO_MANIFEST_DIR"), "/tests/raised.txt");

/// What is known of a function besides its operations.
#[derive(serde::Deserialize, Default)]
struct About {
    spaces: Vec<String>,
    params: u32,
    /// Where the parameters come in, and what else could be one.
    places: Vec<(u32, u64, u32)>,
    /// Which parameters are floating-point numbers.
    reals: Vec<u32>,
    gives_real: bool,
    gives_signed: bool,
    registers: Vec<(u32, u64, u32, String)>,
    functions: Vec<u64>,
    names: BTreeMap<u64, String>,
    /// Where arguments come in that have no name.
    #[serde(skip)]
    unnamed: Vec<(u32, u64)>,
}

impl About {
    fn signature(&self) -> Signature {
        let place = |(space, offset, size): &(u32, u64, u32)| Place {
            space: *space,
            offset: *offset,
            size: *size,
        };
        Signature {
            params: self.params,
            returns: true,
            gives_signed: self.gives_signed,
            real_result: self.gives_real.then_some(8),
            reals: self.reals.iter().map(|index| (*index, 8)).collect(),
            registers: self.places.iter().map(place).collect(),
            ..Signature::default()
        }
    }

    fn named(&self, address: u64, start: &str, out: &mut String) {
        match self.names.get(&address) {
            Some(name) => out.push_str(name),
            None => write!(out, "{start}_{address:08x}").unwrap(),
        }
    }
}

impl Around for About {
    fn is_function(&self, address: u64) -> bool {
        self.functions.contains(&address)
    }

    fn register(&self, place: Place) -> Option<&str> {
        let mut known = self.registers.iter();
        let found = known.find(|(space, offset, size, _)| {
            (*space, *offset, *size) == (place.space, place.offset, place.size)
        });
        found.map(|(.., name)| &**name)
    }

    fn called(&self, _: u64) -> Called {
        Called::default()
    }

    fn forks(&self, name: &str) -> bool {
        name == "fork"
    }

    fn library(&self, _: u64) -> Option<&str> {
        None
    }

    fn unnamed(&self, place: Place) -> Option<usize> {
        let mut unnamed = self.unnamed.iter();
        unnamed.position(|one| *one == (place.space, place.offset))
    }

    fn widths(&self) -> Widths {
        let (address, long) = (64, 64);
        Widths { address, long }
    }
}

impl Names for About {
    fn function(&self, address: u64, out: &mut String) {
        self.named(address, "FUN", out);
    }

    fn global(&self, address: u64, out: &mut String) {
        self.named(address, "DAT", out);
    }
}

fn raised(text: &str, about: &About) -> Result<Tree, Unshaped> {
    let spaces: Vec<_> = about
        .spaces
        .iter()
        .map(|name| name.as_str().into())
        .collect();
    let function = Function::from_text(text, &spaces).expect("it is a function");
    let mut tree = Tree::default();
    ouro_tree::raise(&function, &about.signature(), about, &mut tree)?;
    Ok(tree)
}

fn written(text: &str, name: &str, about: &About, language: Language) -> Result<String, Unshaped> {
    let mut out = String::new();
    let printer = Printer {
        tree: &raised(text, about)?,
        names: about,
        language,
    };
    printer.write(name, &mut out);
    Ok(out)
}

/// One function of the record, and what it comes out as now.
struct Case<'a> {
    title: &'a str,
    /// What it is given, as the record has it.
    given: &'a str,
    wanted: &'a str,
    made: String,
}

impl<'a> Case<'a> {
    fn read(case: &'a str) -> Self {
        let (title, rest) = case.split_once('\n').expect("it has a title");
        let (given, wanted) = rest.rsplit_once("\n---\n").expect("it has C");
        let (about, text) = given.split_once("\n---\n").expect("it has a text");
        let name = fitting(title.split(' ').nth(1).expect("it has a name"), Language::C);
        let about: About = serde_json::from_str(about).unwrap();
        Self {
            title,
            given,
            wanted,
            made: written(text, &name, &about, Language::C).unwrap(),
        }
    }
}

#[test]
fn the_corpus_reads_as_it_did() {
    let record = std::fs::read_to_string(RECORD).unwrap();
    let cases: Vec<_> = record.split("=== ").skip(1).map(Case::read).collect();
    if std::env::var_os("OURO_RECORD").is_some() {
        let mut again = String::new();
        for Case {
            title, given, made, ..
        } in &cases
        {
            write!(again, "=== {title}\n{given}\n---\n{made}").unwrap();
        }
        return std::fs::write(RECORD, again).unwrap();
    }
    let different = cases.iter().filter(|case| case.made != case.wanted);
    let different: Vec<_> = different
        .map(|case| format!("{}\n{}", case.title, case.made))
        .collect();
    assert!(different.is_empty(), "{}", different.join("\n"));
    assert_eq!(cases.len(), 150);
}

#[test]
fn a_tree_is_read_as_it_was_written_down() {
    let record = std::fs::read_to_string(RECORD).unwrap();
    for case in record.split("=== ").skip(1) {
        let parts: Vec<_> = case.split("\n---\n").collect();
        let about: About = serde_json::from_str(parts[0].split_once('\n').unwrap().1).unwrap();
        let tree = raised(parts[1], &about).unwrap();
        let kept = serde_json::to_string(&tree).unwrap();
        let again: Tree = serde_json::from_str(&kept).unwrap();
        let read = |tree: &Tree| {
            let mut out = String::new();
            let printer = Printer {
                tree,
                names: &about,
                language: Language::C,
            };
            printer.write("f", &mut out);
            out
        };
        assert_eq!(read(&again), read(&tree));
        assert_eq!(serde_json::to_string(&again).unwrap(), kept);
    }
}

/// A function given an address in `RDI` and a number in `ESI`.
fn small(blocks: &str, language: Language) -> Result<String, Unshaped> {
    small_with(2, blocks, language)
}

/// The same with only so many of its arguments given a name.
fn small_with(params: u32, blocks: &str, language: Language) -> Result<String, Unshaped> {
    small_of(&taking(params), blocks, language)
}

/// What is known of a function that takes an address and a number, the first
/// `params` of them by a name.
fn taking(params: u32) -> About {
    About {
        spaces: vec!["const".into(), "ram".into(), "register".into()],
        params,
        places: [(2, 56, 8), (2, 48, 8)][..params as usize].to_vec(),
        unnamed: vec![(2, 8), (2, 48)],
        ..About::default()
    }
}

fn small_of(about: &About, blocks: &str, language: Language) -> Result<String, Unshaped> {
    let text = format!(
        r#""func.func"() <{{function_type = () -> (), sym_name = "f"}}> ({{
  %p = "pcode.input"() <{{varnode = #pcode.varnode<"register", 56, 8>}}> : () -> i64
  %n = "pcode.input"() <{{varnode = #pcode.varnode<"register", 48, 4>}}> : () -> i32
  %zero = "pcode.const"() <{{value = 0 : i32}}> : () -> i32
  %is_zero = "pcode.int_equal"(%n, %zero) : (i32, i32) -> i8
  %test = "pcode.bool"(%is_zero) : (i8) -> i1
{blocks}}}) : () -> ()
"#
    );
    written(&text, "f", about, language)
}

#[test]
fn a_loop_with_two_ways_in_goes_round_by_a_jump_back() {
    let blocks = r#"  "cf.cond_br"(%test)[^bb1, ^bb2] <{operandSegmentSizes = array<i32: 1, 0, 0>}> : (i1) -> ()
^bb1:
  "cf.br"()[^bb2] : () -> ()
^bb2:
  "cf.br"()[^bb1] : () -> ()
"#;
    let c = small(blocks, Language::C).unwrap();
    let wanted = "    if (param_2 != 0) goto L2;
L1:
L2:
    goto L1;
}
";
    assert!(c.ends_with(wanted), "{c}");
}

#[test]
fn an_operation_that_is_not_raised_is_named() {
    let blocks = r#"  "llvm.fence"() : () -> ()
  "pcode.return"() : () -> ()
"#;
    let refused = small(blocks, Language::C).unwrap_err();
    assert_eq!(refused.to_string(), "`llvm.fence` is not raised");
}

/// The C of a function that lies as deep as any may. To go through it takes
/// more stack than a test has: here it is as much as the engine gives a thread.
fn deep(blocks: String) -> Result<String, Unshaped> {
    let on = std::thread::Builder::new().stack_size(1 << 28);
    let made = on.spawn(move || small(&blocks, Language::C)).unwrap();
    made.join().unwrap()
}

#[test]
fn what_would_lie_too_deep_gets_a_variable() {
    // A sum of 5,000 parts: each is read once, by the next one.
    let mut blocks = String::from("  %v0 = \"pcode.load\"(%p) : (i64) -> i32\n");
    for at in 1..5_000 {
        let before = at - 1;
        let sum = format!("  %v{at} = \"pcode.int_add\"(%v{before}, %n) : (i32, i32) -> i32\n");
        blocks.push_str(&sum);
    }
    blocks.push_str("  \"pcode.return\"(%v4999) : (i32) -> ()\n");
    // 1,000 of them lie in the one that is a statement of its own.
    assert_eq!(most_in_a_line(&deep(blocks).unwrap(), " + "), Some(1_001));
}

fn most_in_a_line(c: &str, sign: &str) -> Option<usize> {
    c.lines().map(|line| line.matches(sign).count()).max()
}

/// Statements that keep a block from being joined to another.
const WORK: &str = "  \"pcode.store\"(%p, %n) : (i64, i32) -> ()\n";

/// What a function of many blocks is written as. Each does its work and goes one
/// of two ways, to the blocks of these numbers. The function ends after the last
/// one.
fn asking(each: impl Iterator<Item = (&'static str, [usize; 2])>) -> Result<String, Unshaped> {
    let mut blocks = String::new();
    for (at, (work, [one, other])) in each.enumerate() {
        let next = at + 1;
        let block = format!(
            r#"{work}  "cf.cond_br"(%test)[^bb{one}, ^bb{other}] <{{operandSegmentSizes = array<i32: 1, 0, 0>}}> : (i1) -> ()
^bb{next}:
"#
        );
        blocks.push_str(&block);
    }
    blocks.push_str("  \"pcode.return\"() : () -> ()\n");
    deep(blocks)
}

#[test]
fn no_more_tests_are_joined_than_can_lie_one_in_another() {
    // `if (a && b && ...) *p = n;`, 5,000 of them.
    let tests = (1..=5_000).map(|next| ("", [next, 5_001]));
    let c = asking(tests.chain([(WORK, [5_001; 2])])).unwrap();
    assert_eq!(most_in_a_line(&c, " && "), Some(999));
}

#[test]
fn a_function_with_too_many_blocks_one_in_another_is_refused() {
    let nested = |count| asking((1..=count).map(|next| (WORK, [next, count])));
    assert!(nested(20_000).is_ok());
    assert_eq!(nested(20_001).unwrap_err(), Unshaped::Deep);
    // As many that lie side by side are none too many.
    let two = |at: usize| [2 * at + 1, 2 * at + 2].map(|to| to.min(20_001));
    let side_by_side = asking((0..20_001).map(|at| (WORK, two(at))));
    assert_eq!(side_by_side.err(), None);
}

#[test]
fn a_function_with_too_many_loops_one_in_another_is_refused() {
    // The blocks of the second half each go back to one of the first half.
    let looped = |count| {
        let back = |at| if 2 * at < count { at + 1 } else { count - at };
        asking((0..count).map(|at| (WORK, [at + 1, back(at)])))
    };
    assert!(looped(200).is_ok());
    assert_eq!(looped(1_000).unwrap_err(), Unshaped::Deep);
}

#[test]
fn each_language_has_its_own_casts() {
    let blocks = r#"  "pcode.store"(%p, %n) : (i64, i32) -> ()
  "pcode.return"() : () -> ()
"#;
    let c = small(blocks, Language::C).unwrap();
    assert!(c.contains("*(uint32_t *)param_1 = param_2;"), "{c}");
    let cxx = small(blocks, Language::Cxx).unwrap();
    assert!(
        cxx.contains("*reinterpret_cast<uint32_t *>(param_1) = param_2;"),
        "{cxx}"
    );
}

#[test]
fn a_number_is_read_with_its_sign_only_where_that_was_meant() {
    // Of two numbers that were widened with their signs.
    let made = |op: &str, given: &str| {
        let blocks = format!(
            r#"  %one = "pcode.int_sext"(%n) : (i32) -> i64
  %held = "pcode.load"(%p) : (i64) -> i32
  %other = "pcode.int_sext"(%held) : (i32) -> i64
  %plain = "pcode.{op}"(%one, %other) : (i64, i64) -> i64
  %turned = "pcode.bool_negate"(%plain) : (i64) -> i64
  "pcode.return"(%{given}) : (i64) -> ()
"#
        );
        small(&blocks, Language::C).unwrap()
    };
    let (one, other) = ("(int64_t)param_2", "(int64_t)(int32_t)*(uint32_t *)param_1");
    let unsigned = |sign: &str| format!(" (uint64_t){one} {sign} (uint64_t){other};");
    for (op, given, wanted) in [
        ("int_div", "plain", unsigned("/")),
        ("int_rem", "plain", unsigned("%")),
        ("int_less", "plain", unsigned("<")),
        ("int_lessequal", "plain", unsigned("<=")),
        ("int_less", "turned", unsigned(">=")),
        ("int_lessequal", "turned", unsigned(">")),
        (
            "int_right",
            "plain",
            format!(" (uint64_t){one} >> ({other});"),
        ),
        ("int_add", "plain", format!(" {one} + {other};")),
    ] {
        let c = made(op, given);
        assert!(c.contains(&wanted), "{c}");
    }
}

/// The C of a function that reads a number of so many bits at its argument,
/// and another 8 bytes on, and gives the first back with its sign unless `last`
/// does something else.
fn with_a_sign(bits: u32, last: &str) -> String {
    let blocks = format!(
        r#"  %held = "pcode.load"(%p) : (i64) -> i{bits}
  %wide = "pcode.int_sext"(%held) : (i{bits}) -> i64
  %eight = "pcode.const"() <{{value = 8 : i64}}> : () -> i64
  %next = "pcode.int_add"(%p, %eight) : (i64, i64) -> i64
  %beside = "pcode.load"(%next) : (i64) -> i{bits}
{last}  "pcode.return"(%wide) : (i64) -> ()
"#
    );
    small(&blocks, Language::C).unwrap()
}

#[test]
fn narrow_numbers_are_the_same_where_their_bits_are() {
    let asked = |bits: u32, other: &str, question: &str| {
        let made = if other.starts_with('%') {
            format!("\"pcode.copy\"({other}) : (i{bits}) -> i{bits}")
        } else {
            format!("\"pcode.const\"() <{{value = {other} : i{bits}}}> : () -> i{bits}")
        };
        let last = format!(
            r#"  %other = {made}
  %same = "pcode.{question} : (i{bits}, i{bits}) -> i8
  %flag = "pcode.bool"(%same) : (i8) -> i1
  "cf.cond_br"(%flag)[^bb1, ^bb2] <{{operandSegmentSizes = array<i32: 1, 0, 0>}}> : (i1) -> ()
^bb1:
  "pcode.return"(%p) : (i64) -> ()
^bb2:
"#
        );
        with_a_sign(bits, &last)
    };
    // C makes an `int` of 8 and 16 bits, and reads 32 as its bits are.
    for (bits, other, is_cast) in [
        (8, "142", true),
        (8, "127", false),
        (8, "%beside", true),
        (8, "%held", false),
        (16, "40000", true),
        (32, "4000000000", false),
    ] {
        for question in [
            r#"int_equal"(%held, %other)"#,
            r#"int_notequal"(%other, %held)"#,
        ] {
            let c = asked(bits, other, question);
            let cast = format!("(uint{bits}_t)local_2");
            assert_eq!(c.contains(&cast), is_cast, "{other}: {c}");
        }
    }
}

#[test]
fn a_switch_goes_by_a_number_as_its_cases_are_read() {
    // `~x` has the sign of `x`, whatever asks for it.
    let chosen = |cases: &str| {
        let last = format!(
            r#"  %by = "pcode.int_negate"(%held) : (i8) -> i8
  "cf.switch"(%by)[^bb1, ^bb2, ^bb3] <{{case_operand_segments = array<i32: 0, 0, 0>, case_values = array<i64: {cases}>}}> : (i8) -> ()
^bb2:
  "pcode.return"(%p) : (i64) -> ()
^bb3:
  "pcode.return"(%next) : (i64) -> ()
^bb1:
"#
        );
        with_a_sign(8, &last)
    };
    for (cases, by, last) in [
        ("100, -114", "switch ((uint8_t)~local_2)", "case 142:"),
        ("1, -1", "switch ((int8_t)~local_2)", "case -1:"),
        ("100, 101", "switch (~local_2)", "case 101:"),
    ] {
        let c = chosen(cases);
        assert!(c.contains(by) && c.contains(last), "{cases}: {c}");
    }
}

/// The C of `uses` of a number `%x`, and of `%by`: `all` less what `mask`
/// leaves of an argument.
fn shifted(all: u32, mask: u32, uses: &str) -> String {
    let blocks = format!(
        r#"  %x = "pcode.load"(%p) : (i64) -> i32
  %all = "pcode.const"() <{{value = {all} : i32}}> : () -> i32
  %mask = "pcode.const"() <{{value = {mask} : i32}}> : () -> i32
  %less = "pcode.int_and"(%n, %mask) : (i32, i32) -> i32
  %by = "pcode.int_sub"(%all, %less) : (i32, i32) -> i32
{uses}  "pcode.return"(%y) : (i32) -> ()
"#
    );
    small(&blocks, Language::C).unwrap()
}

#[test]
fn a_shift_that_may_go_by_all_bits_takes_two_steps() {
    let once = |all, mask, op| {
        let uses = format!("  %y = \"pcode.{op}\"(%x, %by) : (i32, i32) -> i32\n");
        shifted(all, mask, &uses)
    };
    let x = "*(uint32_t *)param_1";
    for (op, sign) in [("int_right", ">>"), ("int_left", "<<")] {
        let c = once(32, 31, op);
        let wanted = format!("return ({x} {sign} 1) {sign} (31 - (param_2 & 0x1f));");
        assert!(c.contains(&wanted), "{c}");
    }
    // Two read how far it goes, so it has a variable.
    let twice = "  %z = \"pcode.int_right\"(%x, %by) : (i32, i32) -> i32
  %y = \"pcode.int_xor\"(%z, %by) : (i32, i32) -> i32\n";
    let c = shifted(32, 31, twice);
    assert!(c.contains(&format!("({x} >> 1) >> (local_2 - 1)")), "{c}");
    // It never goes by all bits, or may go by more, or it is no shift.
    for (all, mask, op, sign) in [
        (16, 31, "int_right", ">>"),
        (32, 63, "int_right", ">>"),
        (32, 31, "int_div", "/"),
    ] {
        let c = once(all, mask, op);
        let wanted = format!("return {x} {sign} ({all} - (param_2 & {mask:#x}));");
        assert!(c.contains(&wanted), "{c}");
    }
}

/// The C of a shift of a number by `(n <= most) * (all - n)`.
fn cleared(op: &str, most: u32, all: u32) -> String {
    let blocks = format!(
        r#"  %x = "pcode.load"(%p) : (i64) -> i32
  %most = "pcode.const"() <{{value = {most} : i32}}> : () -> i32
  %all = "pcode.const"() <{{value = {all} : i32}}> : () -> i32
  %fits = "pcode.int_lessequal"(%n, %most) : (i32, i32) -> i32
  %less = "pcode.int_sub"(%all, %n) : (i32, i32) -> i32
  %by = "pcode.int_mult"(%fits, %less) : (i32, i32) -> i32
  %y = "pcode.{op}"(%x, %by) : (i32, i32) -> i32
  "pcode.return"(%y) : (i32) -> ()
"#
    );
    small(&blocks, Language::C).unwrap()
}

#[test]
fn a_shift_by_nothing_or_all_bits_has_room_for_both() {
    let x = "*(uint32_t *)param_1";
    let by = "(param_2 <= 32) * (32 - param_2)";
    for (op, wanted) in [
        ("int_left", format!("(uint64_t){x} << ({by})")),
        ("int_right", format!("(uint64_t){x} >> ({by})")),
        (
            "int_sright",
            format!("(int64_t)(int32_t){x} >> ((int32_t)({by}))"),
        ),
    ] {
        let c = cleared(op, 32, 32);
        assert!(c.contains(&wanted), "{c}");
    }
    // It goes by fewer bits than all, or this says nothing of how far.
    for (most, all) in [(32, 31), (31, 32)] {
        let c = cleared("int_left", most, all);
        let wanted = format!("return {x} << ((param_2 <= {most}) * ({all} - param_2));");
        assert!(c.contains(&wanted), "{c}");
    }
}

#[test]
fn the_first_way_out_that_gives_anything_says_what_is_given() {
    let blocks = r#"  "cf.cond_br"(%test)[^bb1, ^bb2] <{operandSegmentSizes = array<i32: 1, 0, 0>}> : (i1) -> ()
^bb1:
  "pcode.return"() : () -> ()
^bb2:
  "cf.cond_br"(%test)[^bb3, ^bb4] <{operandSegmentSizes = array<i32: 1, 0, 0>}> : (i1) -> ()
^bb3:
  "pcode.return"(%n) : (i32) -> ()
^bb4:
  "pcode.return"(%p) : (i64) -> ()
"#;
    let c = small(blocks, Language::C).unwrap();
    assert!(c.starts_with("uint32_t f("), "{c}");
}

#[test]
fn what_is_read_before_a_loop_is_not_read_again_in_it() {
    // The loop hands on what was found, and then writes over where that was.
    let blocks = r#"  %four = "pcode.const"() <{value = 4 : i64}> : () -> i64
  %to = "pcode.int_add"(%p, %four) : (i64, i64) -> i64
  %x = "pcode.load"(%p) : (i64) -> i32
  "cf.br"()[^bb1] : () -> ()
^bb1:
  "pcode.store"(%to, %x) : (i64, i32) -> ()
  "pcode.store"(%p, %n) : (i64, i32) -> ()
  "cf.cond_br"(%test)[^bb1, ^bb2] <{operandSegmentSizes = array<i32: 1, 0, 0>}> : (i1) -> ()
^bb2:
  "pcode.return"() : () -> ()
"#;
    let c = small(blocks, Language::C).unwrap();
    assert!(c.contains("    local_1 = *(uint32_t *)param_1;\n"), "{c}");
    assert!(
        c.contains(" *(uint32_t *)(param_1 + 4) = local_1;\n"),
        "{c}"
    );
}

/// Blocks that keep a number in the frame, and hand on what is read there.
const KEPT: &str = r#"  "pcode.store"(%kept, %x) : (i64, i32) -> ()
  %again = "pcode.load"(%kept) : (i64) -> i32
  "cf.br"(%again)[^bb1] : (i32) -> ()
^bb1(%handed: i32):
  "pcode.store"(%p, %handed) : (i64, i32) -> ()
  "pcode.return"() : () -> ()
"#;

#[test]
fn a_real_number_is_one_wherever_it_is_kept() {
    let frame = r#"  %kept = "high.var"() <{offset = -16 : i64, size = 4 : i64}> : () -> i64
"#;
    let summed = r#"  %held = "pcode.load"(%p) : (i64) -> i32
  %x = "pcode.float_add"(%held, %held) : (i32, i32) -> i32
"#;
    let made = small(&[frame, summed, KEPT].concat(), Language::C).unwrap();
    // A parameter says it by itself.
    let about = About {
        reals: vec![1],
        ..taking(2)
    };
    let given = frame.to_owned() + &KEPT.replace("%x", "%n");
    let given = small_of(&about, &given, Language::C).unwrap();
    for c in [made, given] {
        assert!(c.contains("    float frame_10;\n    float local_"), "{c}");
        assert!(c.contains("    *(float *)param_1 = local_"), "{c}");
    }
}

#[test]
fn what_is_set_to_the_same_number_is_not_all_one() {
    // Two blocks are handed it, or two objects of the frame are set to it.
    for handed in ["%zero", "%unset"] {
        let blocks = format!(
            r#"  %unset = "pcode.undef"() : () -> i32
  "cf.cond_br"(%test, {handed}, {handed})[^bb1, ^bb2] <{{operandSegmentSizes = array<i32: 1, 1, 1>}}> : (i1, i32, i32) -> ()
^bb1(%a: i32):
  %less = "pcode.int_sless"(%a, %n) : (i32, i32) -> i8
  "pcode.return"(%less) : (i8) -> ()
^bb2(%b: i32):
  "pcode.return"(%b) : (i32) -> ()
"#
        );
        let c = small(&blocks, Language::C).unwrap();
        let wanted = "    int32_t local_1;\n    uint32_t local_2;\n";
        assert!(c.contains(wanted), "{c}");
        // Where nobody gave a number, nothing is set.
        assert_eq!(c.contains("local_1 = 0;"), handed == "%zero", "{c}");
        assert_eq!(
            c.matches("local_2 = ").count(),
            usize::from(handed == "%zero"),
            "{c}"
        );
    }
    let blocks = r#"  %real = "high.var"() <{offset = -16 : i64, size = 4 : i64}> : () -> i64
  %whole = "high.var"() <{offset = -8 : i64, size = 4 : i64}> : () -> i64
  %held = "pcode.load"(%p) : (i64) -> i32
  %sum = "pcode.float_add"(%held, %held) : (i32, i32) -> i32
  "pcode.store"(%real, %sum) : (i64, i32) -> ()
  "pcode.store"(%real, %zero) : (i64, i32) -> ()
  "pcode.store"(%whole, %zero) : (i64, i32) -> ()
  "pcode.return"() : () -> ()
"#;
    let c = small(blocks, Language::C).unwrap();
    let wanted = "    float frame_10;\n    uint32_t frame_8;\n";
    assert!(c.contains(wanted), "{c}");
}

#[test]
fn a_parameter_has_the_sign_that_any_part_of_it_is_read_with() {
    let blocks = r#"  %wide = "pcode.input"() <{varnode = #pcode.varnode<"register", 48, 8>}> : () -> i64
  %less = "pcode.int_sless"(%n, %zero) : (i32, i32) -> i8
  "pcode.store"(%p, %wide) : (i64, i64) -> ()
  "pcode.return"(%less) : (i8) -> ()
"#;
    let c = small(blocks, Language::C).unwrap();
    assert!(c.contains("f(uint64_t param_1, int64_t param_2)"), "{c}");
    // How far something is shifted says nothing of a sign.
    let blocks = r#"  %x = "pcode.load"(%p) : (i64) -> i32
  %y = "pcode.int_sright"(%x, %n) : (i32, i32) -> i32
  "pcode.return"(%y) : (i32) -> ()
"#;
    let c = small(blocks, Language::C).unwrap();
    assert!(c.contains("f(uint64_t param_1, uint32_t param_2)"), "{c}");
}

#[test]
fn an_argument_without_a_name_is_read_as_wide_as_it_is_needed() {
    let blocks = r#"  "pcode.store"(%p, %n) : (i64, i32) -> ()
  "pcode.return"() : () -> ()
"#;
    let c = small_with(1, blocks, Language::C).unwrap();
    let taken = "
    va_list unnamed;
    va_start(unnamed, param_1);
    uint64_t unnamed_1 = va_arg(unnamed, uint64_t);
    uint64_t unnamed_2 = va_arg(unnamed, uint64_t);
";
    let read = "*(uint32_t *)param_1 = (uint32_t)unnamed_2;";
    assert!(c.contains(taken) && c.contains(read), "{c}");
}

#[test]
fn values_that_change_places_need_a_spare_variable() {
    let blocks = r#"  "cf.br"(%n, %zero)[^bb1] : (i32, i32) -> ()
^bb1(%a: i32, %b: i32):
  %more = "pcode.int_less"(%a, %n) : (i32, i32) -> i8
  %goes_on = "pcode.bool"(%more) : (i8) -> i1
  "cf.cond_br"(%goes_on, %b, %a)[^bb1, ^bb2] <{operandSegmentSizes = array<i32: 1, 2, 0>}> : (i1, i32, i32) -> ()
^bb2:
  "pcode.return"(%b) : (i32) -> ()
"#;
    let turn = "    while (local_2 < param_2) {
        local_4 = local_3;
        local_3 = local_2;
        local_2 = local_4;
    }
";
    let made = small(blocks, Language::C).unwrap();
    assert!(made.contains(turn), "{made}");
}
