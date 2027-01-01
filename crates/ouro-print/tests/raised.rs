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
    let about = About {
        spaces: vec!["const".into(), "ram".into(), "register".into()],
        params,
        places: [(2, 56, 8), (2, 48, 8)][..params as usize].to_vec(),
        unnamed: vec![(2, 8), (2, 48)],
        ..About::default()
    };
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
    written(&text, "f", &about, language)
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
