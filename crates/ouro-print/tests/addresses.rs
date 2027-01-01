//! Functions made at random that work with addresses, run before and after
//! their variables get the types of what is there: both have to do the same.

mod around;
mod random;
mod run;

use around::Around;
use ouro_print::{Printer, write_layout};
use ouro_tree::{
    BlockId, Callee, ExprId, ExprKind, Operator, StmtId, StmtKind, Tree, Ty, Type, VarId, VarName,
    passes,
};
use random::{Random, least_wrong};

/// How far apart things are in what an address leads to.
const PLACES: [u64; 8] = [0, 0, 8, 8, 16, 4, 12, 1];

const ADDRESS: Ty = Ty::unsigned(64);

/// What is read and written there.
const TYPES: [Ty; 8] = [
    ADDRESS,
    ADDRESS,
    Ty::unsigned(32),
    Ty::unsigned(32),
    Ty::int(32, true),
    Ty::int(64, true),
    Ty::BYTE,
    Ty::real(64),
];

/// Makes a function out of random numbers.
struct Maker {
    random: Random,
    tree: Tree,
    /// Those that can be set, and then the objects of the function's own frame.
    vars: Vec<VarId>,
    /// How many can be set.
    can_be_set: usize,
}

impl Maker {
    fn one_of<T: Copy>(&mut self, these: &[T]) -> T {
        these[self.random.place(these.len())]
    }

    fn var(&mut self) -> ExprId {
        let var = self.vars[self.random.place(self.vars.len())];
        self.tree.read_var(var)
    }

    /// A variable with something added to it.
    fn address(&mut self) -> ExprId {
        let mut address = self.var();
        if self.random.below(6) == 0 {
            let (index, by) = (self.var(), self.one_of(&[4, 8, 24]));
            let by = self.tree.number(by, ADDRESS);
            let index = self.tree.binary(Operator::Mul, index, by, ADDRESS);
            address = self.tree.binary(Operator::Add, address, index, ADDRESS);
        }
        let place = self.one_of(&PLACES);
        if place == 0 {
            return address;
        }
        let op = self.one_of(&[Operator::Add, Operator::Add, Operator::Add, Operator::Sub]);
        let place = self.tree.number(place, ADDRESS);
        self.tree.binary(op, address, place, ADDRESS)
    }

    /// The address of something of a type.
    fn cast(&mut self, ty: Ty) -> ExprId {
        let address = self.address();
        let ty = self.tree.types.pointer(ty);
        self.tree.cast(ty, address)
    }

    fn place(&mut self) -> ExprId {
        let ty = self.one_of(&TYPES);
        let address = self.cast(ty);
        if self.random.below(6) == 0 {
            let index = self.var();
            return self.tree.expr(ExprKind::Element(address, index), ty);
        }
        self.tree.deref(address)
    }

    /// A number as wide as an address.
    fn value(&mut self) -> ExprId {
        match self.random.below(8) {
            0..=2 => self.address(),
            3..=5 => {
                let place = self.place();
                let value = self.tree.read(place);
                self.tree.cast(ADDRESS, value)
            }
            6 => {
                let number = self.random.below(3);
                self.tree.number(number, ADDRESS)
            }
            _ => {
                let (one, other) = (self.var(), self.var());
                let op = self.one_of(&[Operator::Sub, Operator::And]);
                self.tree.binary(op, one, other, ADDRESS)
            }
        }
    }

    fn call(&mut self) -> ExprId {
        let given = if self.random.below(3) == 0 {
            let ty = self.one_of(&TYPES);
            self.cast(ty)
        } else {
            self.value()
        };
        let name = self.tree.texts.add("use");
        self.tree
            .call(Callee::Named(name), &[given], false, ADDRESS)
    }

    fn test(&mut self) -> ExprId {
        let ops = [Operator::Equal, Operator::NotEqual, Operator::Less];
        let (op, one) = (self.one_of(&ops), self.var());
        let other = if self.random.below(2) == 0 {
            self.tree.number(0, ADDRESS)
        } else {
            self.var()
        };
        self.tree.binary(op, one, other, Ty::BOOL)
    }

    fn stmt(&mut self, deep: u32) -> StmtId {
        let kind = match self.random.below(if deep == 0 { 7 } else { 9 }) {
            0 | 1 => {
                let var = self.vars[self.random.place(self.can_be_set)];
                let (place, value) = (self.tree.var(var), self.value());
                StmtKind::Expr(self.tree.assign(place, value))
            }
            2..=4 => {
                let (place, value) = (self.place(), self.value());
                let value = self.tree.cast(self.tree[place].ty, value);
                StmtKind::Expr(self.tree.assign(place, value))
            }
            5 | 6 => StmtKind::Expr(self.call()),
            7 => {
                let test = self.test();
                StmtKind::If(test, self.block(deep - 1), self.block(deep - 1))
            }
            _ => {
                let test = self.test();
                StmtKind::While(test, self.block(deep - 1))
            }
        };
        self.tree.stmt(kind)
    }

    fn block(&mut self, deep: u32) -> BlockId {
        let block = self.tree.block();
        for _ in 0..=self.random.below(4) {
            let stmt = self.stmt(deep);
            self.tree[block].push(stmt);
        }
        block
    }

    fn function(seed: u64) -> Tree {
        let mut maker = Self {
            random: Random(seed),
            tree: Tree::default(),
            vars: Vec::new(),
            can_be_set: 0,
        };
        let params = 1 + maker.random.below(2) as u32;
        for at in 1..=params {
            let param = maker.tree.declare(VarName::Param(at), ADDRESS);
            maker.tree.params.push(param);
            maker.vars.push(param);
        }
        let locals = maker.random.below(3) as u32;
        let locals = (1..=locals).map(|at| maker.tree.declare(VarName::Local(at), ADDRESS));
        let mut locals: Vec<_> = locals.collect();
        maker.can_be_set = maker.vars.len() + locals.len();
        for at in 1..=maker.random.below(3) {
            let count = maker.one_of(&[8, 16, 24, 20]);
            locals.push(object(&mut maker.tree, 64 * at, count));
        }
        maker.vars.extend(&locals);
        let body = maker.block(2);
        let declared = locals
            .into_iter()
            .map(|var| maker.tree.stmt(StmtKind::Local(var)));
        let declared: Vec<_> = declared.collect();
        maker.tree[body].splice(0..0, declared);
        if maker.random.below(2) == 0 {
            let value = maker.value();
            let given = maker.tree.stmt(StmtKind::Return(Some(value)));
            maker.tree[body].push(given);
            maker.tree.gives = ADDRESS;
        }
        maker.tree.body = Some(body);
        maker.tree
    }
}

/// An object of a function's own frame, which is so many bytes.
fn object(tree: &mut Tree, at: u64, count: u64) -> VarId {
    let bytes = tree.types.add(Type::Array(Ty::BYTE, count));
    tree.declare(VarName::Frame(at), bytes)
}

/// A program that nothing is known of but where the function begins.
fn nothing_around() -> Around {
    let around = r#"{"names": {}, "library": [], "word": 8, "os": "linux", "entry": 4096}"#;
    serde_json::from_str(around).unwrap()
}

fn written(tree: &Tree, around: &Around) -> String {
    let mut out = String::new();
    let printer = Printer {
        tree,
        names: around,
        language: around.language(),
    };
    printer.write("f", &mut out);
    out
}

/// What an address is of and what is said to be there are the same.
fn is_typed(tree: &Tree) -> bool {
    tree.all_exprs()
        .into_iter()
        .all(|expr| match tree[expr].kind {
            ExprKind::Deref(address) | ExprKind::Element(address, _) => {
                tree.types.pointee(tree[address].ty) == Some(tree[expr].ty)
            }
            ExprKind::Member(..) => tree
                .part_of(expr)
                .is_some_and(|part| part.ty == tree[expr].ty),
            ExprKind::Address(place) => tree.types.pointee(tree[expr].ty) == Some(tree[place].ty),
            _ => true,
        })
}

/// The place that a line of a definition calls a field after, how many bytes
/// each thing in it has, and how many there are.
fn field_in_c(line: &str) -> Option<[u64; 3]> {
    let (ty, name) = line.trim_matches([' ', ';', ']']).rsplit_once(' ')?;
    let (name, count) = name.split_once('[').unwrap_or((name, "1"));
    let place = u64::from_str_radix(name.rsplit_once('_')?.1, 16).ok()?;
    let bits = ty.trim_matches(|one: char| !one.is_ascii_digit());
    let width = bits.parse().map_or(8, |bits: u64| bits / 8);
    Some([place, width, count.parse().ok()?])
}

/// How many bytes C gives a structure. None where a field is not at the place
/// that it is called after.
fn size_in_c(definition: &str) -> Option<u64> {
    let is_packed = definition.contains("packed");
    let (mut end, mut widest) = (0_u64, 1);
    for line in definition.lines().filter(|line| line.starts_with(' ')) {
        let [place, width, count] = field_in_c(line)?;
        let even = if is_packed { 1 } else { width };
        if end.next_multiple_of(even) != place {
            return None;
        }
        end = place + width * count;
        widest = widest.max(even);
    }
    Some(end.next_multiple_of(widest))
}

/// Whether each object of a function's own is as large as it was. C makes one
/// that holds a word a whole number of words.
fn is_as_large(before: &Tree, after: &Tree) -> bool {
    let stmts = before.all_stmts().into_iter();
    let mut objects = stmts.filter_map(|stmt| {
        let StmtKind::Local(var) = before[stmt].kind else {
            return None;
        };
        let Type::Array(_, count) = before.types.get(before[var].ty) else {
            return None;
        };
        Some((count, after.layout(after[var].ty)?))
    });
    objects.all(|(count, layout)| {
        let mut definition = String::new();
        write_layout(after, layout, &mut definition);
        let size = size_in_c(&definition);
        size.is_some_and(|size| (count..count + 8).contains(&size))
    })
}

#[test]
fn a_function_does_the_same_with_the_types_of_what_is_there() {
    let around = nothing_around();
    let wrong = least_wrong(|seed| {
        let before = run::all_set(&Maker::function(seed));
        let mut after = before.clone();
        passes::pointers(&mut after, around.entry, &around);
        let difference = run::difference(&before, &after, &around);
        let difference = difference.or_else(|| (!is_typed(&after)).then(|| "a type".to_owned()));
        let is_kept = is_as_large(&before, &after);
        let difference = difference.or_else(|| (!is_kept).then(|| "a size".to_owned()));
        let [before, after] = [&before, &after].map(|tree| written(tree, &around));
        difference.map(|difference| format!("{before}\n{after}\n{difference}"))
    });
    assert!(wrong.is_none(), "{}", wrong.unwrap_or_default());
}

/// The address so many bytes past what a variable holds.
fn past(tree: &mut Tree, var: VarId, place: u64) -> ExprId {
    let address = tree.read_var(var);
    if place == 0 {
        return address;
    }
    let place = tree.number(place, ADDRESS);
    tree.binary(Operator::Add, address, place, ADDRESS)
}

fn call_of(tree: &mut Tree, name: &str, given: &[ExprId]) -> StmtId {
    let name = tree.texts.add(name);
    let call = tree.call(Callee::Named(name), given, false, Ty::VOID);
    tree.stmt(StmtKind::Expr(call))
}

/// A statement that uses what has a type so many bytes past what a variable
/// holds.
fn use_of(tree: &mut Tree, var: VarId, place: u64, ty: Ty) -> StmtId {
    let (address, to) = (past(tree, var, place), tree.types.pointer(ty));
    let address = tree.cast(to, address);
    let there = tree.deref(address);
    let value = tree.read(there);
    call_of(tree, "use", &[value])
}

/// The C of a function that reads these at places of its own past what it is
/// given, once that has its type.
fn reading(places: &[(u64, Ty)]) -> String {
    let mut tree = Tree::default();
    let param = tree.declare(VarName::Param(1), ADDRESS);
    tree.params.push(param);
    reading_of(&mut tree, param, places)
}

/// The same of one that clears an object of its own first and reads them there,
/// after the structures that it has.
fn reading_object(count: u64, places: &[(u64, Ty)]) -> String {
    reading_handed(count, &[], places)
}

/// The same of one that hands addresses in its object to functions as well.
fn reading_handed(count: u64, handed: &[(&str, u64)], places: &[(u64, Ty)]) -> String {
    let mut tree = Tree::default();
    let var = object(&mut tree, count, count);
    let body = tree.block();
    let declared = tree.stmt(StmtKind::Local(var));
    let cleared = clearing(&mut tree, var, count);
    tree[body].extend([declared, cleared]);
    for (name, place) in handed {
        let address = past(&mut tree, var, *place);
        let call = call_of(&mut tree, name, &[address]);
        tree[body].push(call);
    }
    tree.body = Some(body);
    let text = reading_of(&mut tree, var, places);
    defined(&tree) + &text
}

/// The call that is told how many bytes of an object it has to clear.
fn clearing(tree: &mut Tree, var: VarId, count: u64) -> StmtId {
    let given = [
        tree.read_var(var),
        tree.number(0, Ty::int(32, true)),
        tree.number(count, ADDRESS),
    ];
    call_of(tree, "memset", &given)
}

/// The structures that a function has itself.
fn defined(tree: &Tree) -> String {
    let mut out = String::new();
    for layout in tree.layouts_of(nothing_around().entry) {
        write_layout(tree, layout, &mut out);
    }
    out
}

fn reading_of(tree: &mut Tree, var: VarId, places: &[(u64, Ty)]) -> String {
    let around = nothing_around();
    let body = tree.body.unwrap_or_else(|| tree.block());
    tree.body = Some(body);
    for (place, ty) in places {
        let used = use_of(tree, var, *place, *ty);
        tree[body].push(used);
    }
    passes::pointers(tree, around.entry, &around);
    written(tree, &around)
}

#[test]
fn what_has_several_things_at_places_of_their_own_is_a_structure() {
    let (word, half) = (Ty::unsigned(64), Ty::unsigned(32));
    let wanted = "\
void f(struct s_00001000_1 *param_1)
{
    use(param_1->field_0);
    use(param_1->field_8);
    use(param_1->field_18);
}
";
    let places = [(0, word), (8, half), (24, Ty::real(64))];
    assert_eq!(reading(&places), wanted);
    // Numbers of one type, one after another, are no structure, and no more is
    // a single thing, wherever it is.
    assert!(reading(&[(0, word), (8, word)]).contains("use(param_1[1]);"));
    assert!(reading(&[(8, half), (8, half)]).contains("use(param_1[2]);"));
    assert!(reading(&[(12, word), (12, word)]).contains("use(*(uint64_t *)(param_1 + 12));"));
}

#[test]
fn a_field_is_what_most_uses_say() {
    let (word, half) = (Ty::unsigned(64), Ty::unsigned(32));
    let wanted = "\
void f(struct s_00001000_1 *param_1)
{
    use(param_1->field_8);
    use(*(uint32_t *)&param_1->field_8);
    use(param_1->field_8);
    use(*(uint32_t *)((uint64_t)param_1 + 12));
    use(param_1->field_18);
    use(param_1->field_20);
}
";
    let first = [(8, word), (8, half), (8, word), (12, half)];
    let places = [&first[..], &[(24, Ty::real(64)), (32, Ty::BYTE)]].concat();
    assert_eq!(reading(&places), wanted);
    // At the start, the address of the field is that of the structure.
    let places = [(0, word), (0, word), (0, half), (8, half), (16, half)];
    assert!(reading(&places).contains("use(*(uint32_t *)param_1);"));
}

#[test]
fn an_object_of_the_frame_is_a_structure_itself() {
    let (word, half) = (Ty::unsigned(64), Ty::unsigned(32));
    // The call is told how many bytes there are.
    let wanted = "\
struct s_00001000_1 {
    uint64_t field_0;
    uint32_t field_8;
    uint8_t gap_c[4];
    uint8_t field_10;
    uint8_t gap_11[15];
};
void f(void)
{
    struct s_00001000_1 frame_20;

    memset(&frame_20, 0, 32);
    use(frame_20.field_0);
    use(frame_20.field_8);
    use(frame_20.field_0);
    use(frame_20.field_10);
    use(*(uint32_t *)&frame_20);
    use(*(uint32_t *)((uint64_t)&frame_20 + 4));
    use(*(uint64_t *)((uint64_t)&frame_20 + 32));
}
";
    // What is read past its end is no part of it, and what shares bytes with
    // more that is read has none of its own.
    let places = [(0, word), (8, half), (0, word), (16, Ty::BYTE)];
    let places = [&places[..], &[(0, half), (4, half), (32, word)]].concat();
    assert_eq!(reading_object(32, &places), wanted);
    // It is an array where all of it has one type, if that fits.
    let text = reading_object(16, &[(0, half), (8, half), (12, half)]);
    assert!(text.contains("uint32_t frame_10[4];"), "{text}");
    assert!(reading_object(24, &[(8, word)]).contains("use(frame_18[1]);"));
    assert!(reading_object(23, &[(8, word)]).contains("use(frame_17.field_8);"));
    assert!(reading_object(23, &[(8, Ty::BYTE)]).contains("use(frame_17[8]);"));
}

#[test]
fn what_others_take_an_object_for_counts_as_well() {
    let word = Ty::unsigned(64);
    let text = reading_handed(24, &[("strlen", 8)], &[(0, word), (8, Ty::BYTE)]);
    assert!(text.contains("strlen(&frame_18.field_8);"), "{text}");
    // It is a text more often than it is anything else.
    let text = reading_handed(16, &[("strlen", 0), ("strlen", 0)], &[(8, word)]);
    assert!(text.contains("uint8_t frame_10[16];"), "{text}");
}

#[test]
fn what_is_read_of_several_fields_at_once_is_none() {
    let (word, half, wide) = (Ty::unsigned(64), Ty::unsigned(32), Ty::unsigned(128));
    let wanted = "\
    use(*(uint128_t *)&frame_20);
    use(*(uint128_t *)&frame_20);
    use(frame_20.field_0);
    use(frame_20.field_8);
    use(frame_20.field_8);
    use(frame_20.field_10);
    use(*(uint32_t *)((uint64_t)&frame_20 + 26));
    use(*(uint32_t *)((uint64_t)&frame_20 + 26));
}
";
    let first = [(0, wide), (0, wide), (0, word), (8, word), (8, word)];
    let places = [&first[..], &[(16, wide), (26, half), (26, half)]].concat();
    let text = reading_object(32, &places);
    assert!(text.ends_with(wanted), "{text}");
}
