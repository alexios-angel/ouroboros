//! Functions made at random that work with addresses, run before and after
//! their variables get the types of what is there: both have to do the same.

mod around;
mod random;
mod run;

use std::collections::BTreeMap;
use std::str::Lines;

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
    /// How many times each statement stands there.
    times: u32,
}

impl Maker {
    fn one_of<T: Copy>(&mut self, these: &[T]) -> T {
        these[self.random.place(these.len())]
    }

    fn var(&mut self) -> ExprId {
        let var = self.vars[self.random.place(self.vars.len())];
        self.tree.read_var(var)
    }

    /// A variable, or an address that is kept in memory, with something added
    /// to it.
    fn address(&mut self) -> ExprId {
        let mut address = if self.random.below(4) == 0 {
            let kept = self.cast(ADDRESS);
            let kept = self.tree.deref(kept);
            self.tree.read(kept)
        } else {
            self.var()
        };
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
        let callee = match self.random.place(9) {
            at @ 0..3 => Callee::Function([4096, 8192, 12288][at]),
            3 | 4 => {
                let code = self.address();
                Callee::Value(self.tree.cast(Ty::CODE, code))
            }
            _ => Callee::Named(self.tree.texts.add("use")),
        };
        self.tree.call(callee, &[given], false, ADDRESS)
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
            let numbers = self.random.0;
            for _ in 0..self.times {
                self.random.0 = numbers;
                let stmt = self.stmt(deep);
                self.tree[block].push(stmt);
            }
        }
        block
    }

    fn function(seed: u64) -> Tree {
        let mut maker = Self {
            random: Random(seed),
            tree: Tree::default(),
            vars: Vec::new(),
            can_be_set: 0,
            // Only what has several uses may lie in another field.
            times: if seed.is_multiple_of(4) { 3 } else { 1 },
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

/// A program with the function that is made here, at 4096, and with `g` and `h`.
/// Of some of these it is known what they take and give.
fn program(prototypes: &[(u64, &str)]) -> Around {
    let prototypes: BTreeMap<_, _> = prototypes.iter().copied().collect();
    let around = serde_json::json!({
        "names": {"4096": "f", "8192": "g", "12288": "h"},
        "library": [],
        "prototypes": prototypes,
        "word": 8,
        "os": "linux",
        "entry": 4096,
    });
    serde_json::from_value(around).unwrap()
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
    let place = u64::from_str_radix(name.split('_').nth(1)?, 16).ok()?;
    let bits = ty.trim_matches(|one: char| !one.is_ascii_digit());
    let width = bits.parse().map_or(8, |bits: u64| bits / 8);
    Some([place, width, count.parse().ok()?])
}

/// Where C ends what stands in braces from a place on, and how many bytes the
/// widest number there has. None where a field is not at the place that it is
/// called after. All in a union begins where the first of it does.
fn end_in_c(lines: &mut Lines<'_>, mut start: u64, is_union: bool) -> Option<[u64; 2]> {
    let (mut end, mut widest) = (start, 1);
    while let Some(line) = lines.next().filter(|line| line.trim() != "};") {
        let from = if is_union { start } else { end };
        let [stop, even] = if line.ends_with('{') {
            end_in_c(lines, from, line.contains("union"))?
        } else {
            let is_there = |[at, width, _]: &[u64; 3]| from.next_multiple_of(*width) == *at;
            let [place, width, count] = field_in_c(line).filter(is_there)?;
            start = place;
            [place + width * count, width]
        };
        end = end.max(stop);
        widest = widest.max(even);
    }
    Some([end.next_multiple_of(widest), widest])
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
        let mut lines = definition.lines();
        lines.next();
        let end = end_in_c(&mut lines, 0, false);
        end.is_some_and(|[end, _]| (count..count + 8).contains(&end))
    })
}

/// What is not the same in a function once its variables have their types.
fn difference(function: &Tree, around: &Around) -> Option<String> {
    let before = run::all_set(function);
    let mut after = before.clone();
    passes::pointers(&mut after, around.entry, around);
    let difference = run::difference(&before, &after, around);
    let difference = difference.or_else(|| (!is_typed(&after)).then(|| "a type".to_owned()));
    let is_kept = is_as_large(&before, &after);
    let difference = difference.or_else(|| (!is_kept).then(|| "a size".to_owned()));
    let [before, after] = [&before, &after].map(|tree| written(tree, around));
    difference.map(|difference| format!("{before}\n{after}\n{difference}"))
}

#[test]
fn a_function_does_the_same_with_the_types_of_what_is_there() {
    // What `g` takes `h` gives, and the function itself takes, if its callers
    // were told something already.
    let gives = format!("{}u64", &LEADS_ON[1..]);
    let all = [(8192, LEADS_ON), (12288, &*gives), (4096, LEADS_ON)];
    let programs = [0, 2, 3].map(|count| program(&all[..count]));
    let wrong = least_wrong(|seed| {
        let around = &programs[(seed % 3) as usize];
        difference(&Maker::function(seed), around)
    });
    assert!(wrong.is_none(), "{}", wrong.unwrap_or_default());
}

/// The place at an address where something has a type.
fn place_at(tree: &mut Tree, (address, ty): (ExprId, Ty)) -> ExprId {
    let to = tree.types.pointer(ty);
    let address = tree.cast(to, address);
    tree.deref(address)
}

/// So many bytes past an address.
fn further(tree: &mut Tree, (address, bytes): (ExprId, u64)) -> ExprId {
    if bytes == 0 {
        return address;
    }
    let bytes = tree.number(bytes, ADDRESS);
    tree.binary(Operator::Add, address, bytes, ADDRESS)
}

/// What has a type so many bytes past what a variable holds. Each number but
/// the last one says where the next address is kept.
fn there(tree: &mut Tree, var: VarId, way: &[u64], ty: Ty) -> ExprId {
    let mut value = tree.read_var(var);
    for (place, left) in way.iter().zip((0..way.len()).rev()) {
        let address = further(tree, (value, *place));
        let there = place_at(tree, (address, if left == 0 { ty } else { ADDRESS }));
        value = tree.read(there);
    }
    value
}

/// A statement that uses a value.
fn use_of(tree: &mut Tree, value: ExprId) -> StmtId {
    call_of(tree, "use", &[value])
}

fn call_of(tree: &mut Tree, name: &str, given: &[ExprId]) -> StmtId {
    let name = tree.texts.add(name);
    let call = tree.call(Callee::Named(name), given, false, Ty::VOID);
    tree.stmt(StmtKind::Expr(call))
}

/// Statements that use what is at these places past what a variable holds.
fn uses_of(tree: &mut Tree, (var, these): (VarId, &[(&[u64], Ty)])) -> Vec<StmtId> {
    let each = these.iter().map(|(way, ty)| {
        let value = there(tree, var, way, *ty);
        use_of(tree, value)
    });
    each.collect()
}

/// A statement that sets a variable to a value.
fn set(tree: &mut Tree, (var, value): (VarId, ExprId)) -> StmtId {
    let place = tree.var(var);
    let set = tree.assign(place, value);
    tree.stmt(StmtKind::Expr(set))
}

/// A variable of the function, and the statement that declares it.
fn local(tree: &mut Tree, ty: Ty) -> (VarId, StmtId) {
    let var = tree.declare(VarName::Local(1), ty);
    (var, tree.stmt(StmtKind::Local(var)))
}

/// A second parameter.
fn second(tree: &mut Tree) -> VarId {
    let param = tree.declare(VarName::Param(2), ADDRESS);
    tree.params.push(param);
    param
}

/// So many bytes past what a variable holds.
fn past(tree: &mut Tree, (var, bytes): (VarId, u64)) -> ExprId {
    let start = tree.read_var(var);
    further(tree, (start, bytes))
}

/// [`typed_in`] a program that nothing is known of.
fn typed(make: impl Fn(&mut Tree, VarId) -> Vec<StmtId>) -> String {
    typed_in(&program(&[]), make)
}

/// The C of a function with one parameter and what `make` puts into it, once
/// that has its type, and before it the structures it has.
fn typed_in(around: &Around, make: impl Fn(&mut Tree, VarId) -> Vec<StmtId>) -> String {
    let mut tree = Tree::default();
    let param = tree.declare(VarName::Param(1), ADDRESS);
    tree.params.push(param);
    let (made, body) = (make(&mut tree, param), tree.block());
    tree[body] = made;
    tree.body = Some(body);
    passes::pointers(&mut tree, around.entry, around);
    assert!(is_typed(&tree));
    passes::c_convert(&mut tree, around.entry, around, around.language());
    defined(&tree, around) + &written(&tree, around)
}

/// The structures that a function has itself.
fn defined(tree: &Tree, around: &Around) -> String {
    let mut out = String::new();
    for layout in tree.layouts_of(around.entry) {
        write_layout(tree, layout, &mut out);
    }
    out
}

/// The C of a function that reads these at places of its own past what it is
/// given, once that has its type.
fn reading(places: &[(u64, Ty)]) -> String {
    let text = typed(|tree, param| {
        let values = places.iter();
        let values = values.map(|(place, ty)| there(tree, param, &[*place], *ty));
        let values: Vec<_> = values.collect();
        values
            .into_iter()
            .map(|value| use_of(tree, value))
            .collect()
    });
    let start = text.find("void f(").unwrap();
    text[start..].to_owned()
}

/// The C of a function that clears an object of its own first and reads these
/// there, after the structures that it has.
fn reading_object(count: u64, places: &[(u64, Ty)]) -> String {
    reading_handed(count, &[], places)
}

/// The same of one that hands addresses in its object to functions as well.
fn reading_handed(count: u64, handed: &[(&str, u64)], places: &[(u64, Ty)]) -> String {
    let mut tree = Tree::default();
    let var = object(&mut tree, count, count);
    let declared = tree.stmt(StmtKind::Local(var));
    let mut stmts = vec![declared, clearing(&mut tree, var, count)];
    for (name, place) in handed {
        let address = past(&mut tree, (var, *place));
        stmts.push(call_of(&mut tree, name, &[address]));
    }
    for (place, ty) in places {
        let value = there(&mut tree, var, &[*place], *ty);
        stmts.push(use_of(&mut tree, value));
    }
    typed_as_it_is(tree, stmts)
}

/// The C of a function that does this, once all in it has its type, without what
/// C needs beside that.
fn typed_as_it_is(mut tree: Tree, stmts: Vec<StmtId>) -> String {
    let (body, around) = (tree.block(), program(&[]));
    tree[body] = stmts;
    tree.body = Some(body);
    passes::pointers(&mut tree, around.entry, &around);
    defined(&tree, &around) + &written(&tree, &around)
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
fn a_structure_is_worth_the_lines_that_define_it() {
    let (word, half) = (Ty::unsigned(64), Ty::unsigned(32));
    // One type for all leaves half a cast here, the other sign of a number.
    let text = reading(&[(0, word), (8, word), (16, Ty::int(64, true))]);
    assert!(text.contains("use((int64_t)param_1[2]);"), "{text}");
    let text = reading(&[(0, word), (8, word), (16, half)]);
    assert!(text.contains("use(param_1->field_10);"), "{text}");
    // Eight of one type are too many lines for a single other one.
    let mut places = [(0, word); 9];
    for (at, place) in places.iter_mut().enumerate() {
        place.0 = 8 * at as u64;
    }
    places[8].1 = half;
    let text = reading(&places);
    assert!(text.contains("use(*(uint32_t *)(param_1 + 8));"), "{text}");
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

#[test]
fn what_is_kept_in_a_structure_may_be_an_address() {
    let (word, half) = (Ty::unsigned(64), Ty::unsigned(32));
    let text = typed(|tree, param| {
        let ways: [(&[u64], Ty); 5] = [
            (&[0], half),
            (&[8, 4], half),
            (&[8, 16], word),
            (&[24, 0], half),
            (&[24, 4], half),
        ];
        uses_of(tree, (param, &ways))
    });
    let wanted = "\
struct s_00001000_1 {
    uint8_t gap_0[4];
    uint32_t field_4;
    uint8_t gap_8[8];
    uint64_t field_10;
};
struct s_00001000_2 {
    uint32_t field_0;
    struct s_00001000_1 *field_8;
    uint8_t gap_10[8];
    uint32_t *field_18;
};
void f(struct s_00001000_2 *param_1)
{
    use(param_1->field_0);
    use(param_1->field_8->field_4);
    use(param_1->field_8->field_10);
    use(*param_1->field_18);
    use(param_1->field_18[1]);
}
";
    assert_eq!(text, wanted);
}

#[test]
fn a_field_has_no_type_that_only_a_header_has() {
    let text = typed(|tree, param| {
        let first = uses_of(tree, (param, &[(&[0], Ty::unsigned(32))]));
        let closed = [&[8][..], &[16, 0]].map(|places| {
            let file = there(tree, param, places, ADDRESS);
            call_of(tree, "fclose", &[file])
        });
        [&first[..], &closed].concat()
    });
    let wanted = "\
struct s_00001000_1 {
    uint32_t field_0;
    void *field_8;
    void **field_10;
};
void f(struct s_00001000_1 *param_1)
{
    use(param_1->field_0);
    fclose((FILE *)param_1->field_8);
    fclose(*(FILE **)param_1->field_10);
}
";
    assert_eq!(text, wanted);
}

#[test]
fn what_a_header_declares_needs_no_cast_to_its_own_type() {
    let text = typed(|tree, _| {
        let closed = [("stdin", "FILE"), ("nobody", "DIR")].map(|(name, of)| {
            let of = tree.texts.add(of);
            let of = tree.types.add(Type::Named(of, Ty::VOID));
            let (pointer, text) = (tree.types.pointer(of), tree.texts.add("FILE *"));
            let ty = tree.types.add(Type::Named(text, pointer));
            let name = tree.texts.add(name);
            let place = tree.expr(ExprKind::Outside(name), ty);
            let read = tree.read(place);
            let number = tree.cast(Ty::unsigned(64), read);
            call_of(tree, "fclose", &[number])
        });
        closed.to_vec()
    });
    let wanted = "\
void f(uint64_t param_1)
{
    fclose(stdin);
    fclose((FILE *)nobody);
}
";
    assert_eq!(text, wanted);
}

#[test]
fn what_is_narrower_than_an_address_is_none() {
    let (word, half) = (Ty::unsigned(64), Ty::unsigned(32));
    let text = typed(|tree, param| {
        // The low half of it is read more often.
        let ways: [(&[u64], Ty); 4] = [(&[8], half), (&[8], half), (&[0], word), (&[8, 4], half)];
        uses_of(tree, (param, &ways))
    });
    assert!(text.contains("    uint32_t field_8;\n"), "{text}");
}

/// The C of a function that goes along a list, and uses what is at these places
/// of each thing in it.
fn walking(places: &[(u64, Ty)]) -> String {
    typed(|tree, param| {
        let used = places.iter().map(|(place, ty)| {
            let value = there(tree, param, &[*place], *ty);
            use_of(tree, value)
        });
        let mut each: Vec<_> = used.collect();
        let next = there(tree, param, &[0], ADDRESS);
        each.push(set(tree, (param, next)));
        let (given, none) = (tree.read_var(param), tree.number(0, ADDRESS));
        let test = tree.binary(Operator::NotEqual, given, none, Ty::BOOL);
        let body = tree.block();
        tree[body] = each;
        vec![tree.stmt(StmtKind::While(test, body))]
    })
}

#[test]
fn a_list_leads_on_to_the_same() {
    let wanted = "\
struct s_00001000_1 {
    struct s_00001000_1 *field_0;
    uint32_t field_8;
};
void f(struct s_00001000_1 *param_1)
{
    while (param_1 != 0) {
        use(param_1->field_8);
        param_1 = param_1->field_0;
    }
}
";
    assert_eq!(walking(&[(8, Ty::unsigned(32))]), wanted);
    // The address of the next one says enough to make one of it alone, and more
    // than numbers that are as wide.
    for places in [&[][..], &[(8, ADDRESS)]] {
        let text = walking(places);
        assert!(text.contains("param_1 = param_1->field_0;"), "{text}");
    }
}

#[test]
fn what_two_lead_to_is_one_thing_once_both_are_the_same() {
    let text = typed(|tree, param| {
        let (other, (same, declared)) = (second(tree), local(tree, ADDRESS));
        let first = there(tree, param, &[8, 0], Ty::unsigned(32));
        let last = there(tree, other, &[8, 8], ADDRESS);
        let used = [first, last].map(|value| use_of(tree, value));
        let sets = [param, other].map(|var| {
            let value = tree.read_var(var);
            set(tree, (same, value))
        });
        [&[declared][..], &used, &sets].concat()
    });
    let wanted = "\
struct s_00001000_1 {
    uint32_t field_0;
    uint64_t field_8;
};
void f(struct s_00001000_1 **param_1, struct s_00001000_1 **param_2)
{
    struct s_00001000_1 **local_1;

    use(param_1[1]->field_0);
    use(param_2[1]->field_8);
    local_1 = param_1;
    local_1 = param_2;
}
";
    assert_eq!(text, wanted);
}

/// The C of a function that uses these things past what it is given, and then
/// these past what is eight bytes further on.
fn in_two(whole: &[(&[u64], Ty)], part: &[(&[u64], Ty)]) -> String {
    typed(|tree, param| {
        let (further, declared) = local(tree, ADDRESS);
        let whole = uses_of(tree, (param, whole));
        let part = uses_of(tree, (further, part));
        let eight = past(tree, (param, 8));
        let set = set(tree, (further, eight));
        [&[declared][..], &whole, &[set], &part].concat()
    })
}

#[test]
fn what_lies_in_a_structure_is_no_other_one_like_it() {
    let places: [(&[u64], Ty); 3] = [
        (&[0], Ty::unsigned(32)),
        (&[16], Ty::real(64)),
        (&[24], Ty::BYTE),
    ];
    let wanted = "\
struct s_00001000_1 {
    uint32_t field_0;
    uint8_t gap_4[12];
    double field_10;
    uint8_t field_18;
};
void f(struct s_00001000_1 *param_1)
{
    uint8_t *local_1;

    use(param_1->field_0);
    use(param_1->field_10);
    use(param_1->field_18);
    local_1 = (uint8_t *)((uint64_t)param_1 + 8);
    use(*local_1);
}
";
    assert_eq!(in_two(&places, &[(&[0], Ty::BYTE)]), wanted);
}

#[test]
fn two_addresses_in_a_structure_lead_to_different_things() {
    let half = Ty::unsigned(32);
    let whole: [(&[u64], Ty); 3] = [(&[0, 0], half), (&[8], ADDRESS), (&[16], half)];
    let wanted = "\
struct s_00001000_1 {
    uint32_t *field_0;
    uint64_t field_8;
    uint32_t field_10;
};
void f(struct s_00001000_1 *param_1)
{
    double **local_1;

    use(*param_1->field_0);
    use(param_1->field_8);
    use(param_1->field_10);
    local_1 = (double **)&param_1->field_8;
    use(**local_1);
}
";
    assert_eq!(in_two(&whole, &[(&[0, 0], Ty::real(64))]), wanted);
}

#[test]
fn an_object_of_the_frame_keeps_numbers() {
    let text = typed(|tree, param| {
        let bytes = tree.types.add(Type::Array(Ty::BYTE, 16));
        let (object, declared) = local(tree, bytes);
        let address = past(tree, (object, 8));
        let place = place_at(tree, (address, ADDRESS));
        let value = tree.read_var(param);
        let set = tree.assign(place, value);
        let value = there(tree, object, &[8, 0], Ty::unsigned(32));
        vec![
            declared,
            tree.stmt(StmtKind::Expr(set)),
            use_of(tree, value),
        ]
    });
    let wanted = "\
void f(uint64_t param_1)
{
    uint64_t local_1[2];

    local_1[1] = param_1;
    use(*(uint32_t *)local_1[1]);
}
";
    assert_eq!(text, wanted);
}

#[test]
fn a_number_stays_one_where_it_is_added_to_another() {
    let text = typed(|tree, param| {
        let both = [param, second(tree)];
        let [first, last] = both.map(|var| {
            let (value, by) = (tree.read_var(var), tree.number(24, ADDRESS));
            tree.binary(Operator::Mul, value, by, ADDRESS)
        });
        let [one, other] = both.map(|var| tree.read_var(var));
        let sum = tree.binary(Operator::Add, one, other, ADDRESS);
        let place = place_at(tree, (sum, Ty::BYTE));
        [first, last, tree.read(place)]
            .map(|value| use_of(tree, value))
            .into()
    });
    assert!(
        text.contains("use(*(uint8_t *)(param_1 + param_2));"),
        "{text}"
    );
}

#[test]
fn an_object_begins_with_the_address_of_its_functions() {
    let text = typed(|tree, param| {
        let code = there(tree, param, &[0, 16], ADDRESS);
        let (code, given) = (tree.cast(Ty::CODE, code), tree.read_var(param));
        let call = tree.call(Callee::Value(code), &[given], false, Ty::VOID);
        vec![tree.stmt(StmtKind::Expr(call))]
    });
    let wanted = "\
struct s_00001000_1 {
    code **vtable;
};
void f(struct s_00001000_1 *param_1)
{
    (*param_1->vtable[2])(param_1);
}
";
    assert_eq!(text, wanted);
}

#[test]
fn a_number_is_worked_out_of_the_address_itself() {
    let text = typed(|tree, param| {
        let size = there(tree, param, &[8], Ty::unsigned(32));
        let next = there(tree, param, &[16], ADDRESS);
        let [past, by] = [8, 3].map(|number| tree.number(number, ADDRESS));
        let start = tree.read_var(param);
        let past = tree.binary(Operator::Add, start, past, ADDRESS);
        let number = tree.binary(Operator::Right, past, by, ADDRESS);
        [size, next, number].map(|value| use_of(tree, value)).into()
    });
    // No address of a field, though one is there.
    assert!(
        text.contains("use(((uint64_t)param_1 + 8) >> 3);"),
        "{text}"
    );
}

#[test]
fn what_is_multiplied_is_no_address() {
    let text = typed(|tree, param| {
        let [start, index] = [0, 8].map(|place| there(tree, param, &[place], ADDRESS));
        let by = tree.number(8, ADDRESS);
        let past = tree.binary(Operator::Mul, index, by, ADDRESS);
        let sum = tree.binary(Operator::Add, past, start, ADDRESS);
        let place = place_at(tree, (sum, Ty::unsigned(32)));
        let value = tree.read(place);
        let other = there(tree, param, &[16], Ty::unsigned(32));
        [value, other].map(|value| use_of(tree, value)).into()
    });
    let wanted = "\
struct s_00001000_1 {
    uint32_t *field_0;
    uint64_t field_8;
    uint32_t field_10;
};
void f(struct s_00001000_1 *param_1)
{
    use(param_1->field_0[param_1->field_8 * 2]);
    use(param_1->field_10);
}
";
    assert_eq!(text, wanted);
}

/// A structure with the address of another one in it, as the types of `g`.
const LEADS_ON: &str = "v*s12:s_00002000_1{2+4,4u32+8,8*s12:s_00002000_2{2+4,4u32+16,8u64";

#[test]
fn what_a_callee_says_of_a_structure_goes_for_all_that_is_in_it() {
    let text = typed_in(&program(&[(8192, LEADS_ON)]), |tree, param| {
        let value = there(tree, param, &[8, 4], Ty::unsigned(32));
        let given = tree.read_var(param);
        let call = tree.call(Callee::Function(8192), &[given], false, Ty::VOID);
        vec![tree.stmt(StmtKind::Expr(call)), use_of(tree, value)]
    });
    let wanted = "\
void f(struct s_00002000_1 *param_1)
{
    g(param_1);
    use(param_1->field_8->field_4);
}
";
    assert_eq!(text, wanted);
}

#[test]
fn a_function_keeps_to_what_its_callers_were_told() {
    let told = [(4096, "v*s12:s_00001000_1{1+0,8u64")];
    let text = typed_in(&program(&told), |tree, param| {
        let places = [(0, ADDRESS), (8, Ty::unsigned(32)), (16, ADDRESS)];
        let values = places.map(|(place, ty)| there(tree, param, &[place], ty));
        values.map(|value| use_of(tree, value)).into()
    });
    // The structure it would have made is not left over.
    let wanted = "\
struct s_00001000_1 {
    uint64_t field_0;
};
void f(struct s_00001000_1 *param_1)
{
    use(param_1->field_0);
    use(*(uint32_t *)((uint64_t)param_1 + 8));
    use(*(uint64_t *)((uint64_t)param_1 + 16));
}
";
    assert_eq!(text, wanted);
}

#[test]
fn the_address_of_a_function_is_one_of_code_to_what_keeps_it() {
    let text = typed(|tree, param| {
        let address = past(tree, (param, 8));
        let place = place_at(tree, (address, ADDRESS));
        let function = tree.expr(ExprKind::Function(12288), Ty::CODE);
        let function = tree.cast(ADDRESS, function);
        let set = tree.assign(place, function);
        let code = there(tree, param, &[8], ADDRESS);
        let code = tree.cast(Ty::CODE, code);
        let call = tree.call(Callee::Value(code), &[], false, Ty::VOID);
        [set, call]
            .map(|expr| tree.stmt(StmtKind::Expr(expr)))
            .into()
    });
    let wanted = "\
void f(code **param_1)
{
    param_1[1] = (code *)h;
    (*param_1[1])();
}
";
    assert_eq!(text, wanted);
}

#[test]
fn code_that_takes_a_real_is_called_through_a_cast() {
    let text = typed(|tree, param| {
        let code = there(tree, param, &[0, 16], ADDRESS);
        let (code, given) = (
            tree.cast(Ty::CODE, code),
            there(tree, param, &[8], Ty::real(32)),
        );
        let call = tree.call(Callee::Value(code), &[given], false, Ty::VOID);
        vec![tree.stmt(StmtKind::Expr(call))]
    });
    // Nothing is known of what code takes, so C would hand over a `double`.
    let wanted = "\
struct s_00001000_1 {
    code **vtable;
    float field_8;
};
void f(struct s_00001000_1 *param_1)
{
    ((void (*)(float))param_1->vtable[2])(param_1->field_8);
}
";
    assert_eq!(text, wanted);
}

#[test]
fn an_address_of_addresses_comes_to_an_end() {
    let text = typed(|tree, param| {
        let value = there(tree, param, &[0; 9], ADDRESS);
        vec![use_of(tree, value)]
    });
    let wanted = "\
void f(uint64_t *param_1)
{
    use(****(uint64_t ****)****(uint64_t ****)*param_1);
}
";
    assert_eq!(text, wanted);
}

#[test]
fn what_lies_in_another_thing_of_an_object_is_a_field_as_well() {
    let (word, half) = (Ty::unsigned(64), Ty::unsigned(32));
    let wanted = "\
struct s_00001000_1 {
    union {
        uint64_t field_0;
        uint32_t field_0_4;
    };
    union {
        uint64_t field_8_8;
        uint32_t field_8;
    };
    union {
        uint64_t field_10;
        struct {
            uint8_t gap_10[7];
            uint8_t field_17;
        };
    };
};
void f(void)
{
    struct s_00001000_1 frame_18;

    memset(&frame_18, 0, 24);
    use(frame_18.field_8);
";
    let uses = "    use(frame_18.field_0);
    use(frame_18.field_0_4);
    use(frame_18.field_8);
    use(frame_18.field_8_8);
    use(frame_18.field_10);
    use(frame_18.field_17);
";
    let whole = [(0, word), (0, half), (8, half), (8, word), (16, word)];
    let places = [&whole[..], &[(23, Ty::BYTE)]].concat();
    let often = |times| [&[(8, half)], &places.repeat(times)[..]].concat();
    let wanted = format!("{wanted}{}}}\n", uses.repeat(3));
    assert_eq!(reading_object(24, &often(3)), wanted);
    // Fewer uses are not worth the lines.
    assert!(!reading_object(24, &often(2)).contains("union"));
}

#[test]
fn what_is_no_part_of_a_whole_number_keeps_its_cast() {
    let (word, half, real) = (Ty::unsigned(64), Ty::unsigned(32), Ty::real(64));
    let has = |places: &[(u64, Ty)], wanted: &str| {
        let text = reading_object(24, &places.repeat(3));
        assert!(text.contains(wanted), "{wanted} is not in {text}");
    };
    // Who fills two numbers at once has no third one.
    let filled = [(0, half), (4, half), (0, word), (8, real)];
    has(&filled, "use(*(uint64_t *)&frame_18);");
    // A number of 16 bytes is several things.
    let wide = [(0, word), (16, half), (0, Ty::unsigned(128))];
    has(&wide, "use(*(uint128_t *)&frame_18);");
    // Nothing lies in a number that is no whole one, and none in one that is as
    // wide, be that in another one itself.
    let in_real = [(0, real), (4, half), (8, word)];
    has(&in_real, "use(*(uint32_t *)((uint64_t)&frame_18 + 4));");
    let as_wide = [(0, half), (8, word), (8, real)];
    has(&as_wide, "use(*(double *)&frame_18.field_8);");
    let in_one = [(0, word), (4, half), (4, Ty::real(32)), (8, real)];
    has(&in_one, "use(*(float *)&frame_18.field_4);");
}

/// What reads a word of an object for a `w`, and its half for an `h`.
fn read_by(tree: &mut Tree, var: VarId, letter: char) -> Option<ExprId> {
    let bits = match letter {
        'w' => 64,
        'h' => 32,
        _ => return None,
    };
    Some(there(tree, var, &[8], Ty::unsigned(bits)))
}

/// Statements that do that three times for each letter, and return at an `r`.
fn stmts_of(tree: &mut Tree, var: VarId, letters: &str) -> Vec<StmtId> {
    let each = letters.chars().flat_map(|letter| [letter; 3]);
    let each = each.map(|letter| match read_by(tree, var, letter) {
        Some(value) => use_of(tree, value),
        None => tree.stmt(StmtKind::Return(None)),
    });
    each.collect()
}

/// Whether a word of a structure is in a union with its half in a function that
/// has an `if` which asks for what a letter says, such statements on each side
/// of it, and after it.
fn are_in_a_union(asked: char, [side, other, after]: [&str; 3]) -> bool {
    let mut tree = Tree::default();
    let var = object(&mut tree, 24, 24);
    let [side, other] = [side, other].map(|letters| {
        let block = tree.block();
        tree[block] = stmts_of(&mut tree, var, letters);
        block
    });
    // These make it a structure.
    let mut body = vec![tree.stmt(StmtKind::Local(var))];
    for (place, ty) in [(0, Ty::unsigned(32)), (16, Ty::real(64))] {
        let value = there(&mut tree, var, &[place], ty);
        body.push(use_of(&mut tree, value));
    }
    let asked = read_by(&mut tree, var, asked);
    let asked = asked.unwrap_or_else(|| tree.number(1, Ty::int(32, true)));
    body.push(tree.stmt(StmtKind::If(asked, side, other)));
    body.append(&mut stmts_of(&mut tree, var, after));
    let text = typed_as_it_is(tree, body);
    assert!(text.contains("struct"), "{text}");
    text.contains("union")
}

#[test]
fn what_no_way_comes_by_together_shares_no_bytes() {
    for both in [["w", "", "h"], ["h", "", "w"], ["", "", "wh"]] {
        assert!(are_in_a_union(' ', both), "{both:?}");
    }
    // It is enough that one of the uses is on a way with the other thing.
    assert!(are_in_a_union(' ', ["w", "h", "h"]));
    assert!(are_in_a_union('w', ["w", "h", ""]));
    for in_turn in [["w", "h", ""], ["wr", "", "h"], ["hr", "", "w"]] {
        assert!(!are_in_a_union(' ', in_turn), "{in_turn:?}");
    }
    assert!(!are_in_a_union(' ', ["", "", "wrh"]));
}
