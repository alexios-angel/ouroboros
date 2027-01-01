//! Functions made at random that work with addresses, run before and after
//! their variables get the types of what is there: both have to do the same.

mod around;
mod random;
mod run;

use around::Around;
use ouro_print::Printer;
use ouro_tree::{
    BlockId, Callee, ExprId, ExprKind, Operator, StmtId, StmtKind, Tree, Ty, VarId, VarName, passes,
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
    vars: Vec<VarId>,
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
                let var = self.vars[self.random.place(self.vars.len())];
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
        };
        let params = 1 + maker.random.below(2) as u32;
        for at in 1..=params {
            let param = maker.tree.declare(VarName::Param(at), ADDRESS);
            maker.tree.params.push(param);
            maker.vars.push(param);
        }
        let locals = maker.random.below(3) as u32;
        let locals = (1..=locals).map(|at| maker.tree.declare(VarName::Local(at), ADDRESS));
        let locals: Vec<_> = locals.collect();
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
            _ => true,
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
        let [before, after] = [&before, &after].map(|tree| written(tree, &around));
        difference.map(|difference| format!("{before}\n{after}\n{difference}"))
    });
    assert!(wrong.is_none(), "{}", wrong.unwrap_or_default());
}

/// A statement that uses what has a type so many bytes past what a variable
/// holds.
fn use_of(tree: &mut Tree, var: VarId, place: u64, ty: Ty) -> StmtId {
    let mut address = tree.read_var(var);
    if place != 0 {
        let past = tree.number(place, ADDRESS);
        address = tree.binary(Operator::Add, address, past, ADDRESS);
    }
    let to = tree.types.pointer(ty);
    let address = tree.cast(to, address);
    let there = tree.deref(address);
    let value = tree.read(there);
    let name = tree.texts.add("use");
    let call = tree.call(Callee::Named(name), &[value], false, Ty::VOID);
    tree.stmt(StmtKind::Expr(call))
}

/// The C of a function that reads these at places of its own past what it is
/// given, once that has its type.
fn reading(places: &[(u64, Ty)]) -> String {
    let around = nothing_around();
    let mut tree = Tree::default();
    let param = tree.declare(VarName::Param(1), ADDRESS);
    tree.params.push(param);
    let body = tree.block();
    tree.body = Some(body);
    for (place, ty) in places {
        let used = use_of(&mut tree, param, *place, *ty);
        tree[body].push(used);
    }
    passes::pointers(&mut tree, around.entry, &around);
    written(&tree, &around)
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
