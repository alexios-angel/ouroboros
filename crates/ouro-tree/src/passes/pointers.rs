//! Gives a variable that holds an address the type of what is there.
//!
//! | There                      | Written            |
//! |----------------------------|--------------------|
//! | `*(uint8_t *)(p + 1)`      | `p[1]`             |
//! | `*(uint32_t *)(p + i * 4)` | `p[i]`             |
//! | `f((uint32_t *)(p + 8))`   | `f(p + 2)`         |
//! | `q = *(uint64_t *)(p + 8)` | `q = p[1]`         |
//! | `*(uint32_t *)(p + 8)`     | `p->field_8`       |
//! | `p & 7`                    | `(uint64_t)p & 7`  |
//!
//! A processor keeps an address in a register like any other number. What a
//! program does with it says what it is: something is read or written there, or
//! a function takes or gives it that is known to take or give an address. But
//! what is there may have several types, and the address is worked with as a
//! number too, to align it or to tell how far apart two are. So each type is
//! tried, and the one is taken that most casts go with. Whatever is chosen, the
//! C does the same.
//!
//! What has several things, each at a place of its own, is a structure where
//! more casts go with that than with any one type. An object in the function's
//! own frame is one itself: `x.field_8`.
//!
//! After rev.ng's analysis of data layouts, read for its ideas. None of its
//! code is here.
//!
//! | Module    | What it is                                                 |
//! |-----------|------------------------------------------------------------|
//! | `asked`   | what each use of a variable says of what it holds          |
//! | `calls`   | what those that take and give an address say of it         |
//! | `cells`   | what is kept at an address, and may be one itself          |
//! | `fields`  | structures                                                 |
//! | `nested`  | what lies in another thing of an object                    |
//! | `objects` | objects of the function's own that are structures          |
//! | `write`   | how each use is written once the variable has its type     |

mod asked;
mod calls;
mod cells;
mod fields;
mod nested;
mod objects;
mod write;

use cells::{Cells, Reach};
use rustc_hash::FxHashMap;
use smallvec::SmallVec;

use crate::around::Around;
use crate::declared::Declared;
use crate::editor::Editor;
use crate::tree::{ExprId, Tree, VarId};
use crate::ty::{Ty, Type};

/// Make a variable a pointer to the type that most of what is read and written
/// at the addresses it holds has, where that saves casts.
///
/// What is copied into such a variable or compared with it goes with it, and so
/// does what the function gives. An array of bytes becomes an array of that
/// type, or a structure. `entry` is where the function begins. What `around`
/// knows of it already its callers were written for, so it takes and gives
/// that.
pub fn pointers<'t>(tree: &'t mut Tree, entry: u64, around: &'t dyn Around) {
    let vars = (0..tree.var_count()).map(VarId::new);
    let told = around.prototype(entry);
    let told = told.and_then(|told| told.put_into(tree));
    let mut pass = Pointers {
        known: vars.map(Known::under).collect(),
        sure: Vec::new(),
        uses: Vec::new(),
        waiting: Vec::new(),
        sets: Vec::new(),
        apart: Vec::new(),
        given: Vec::new(),
        gives: None,
        kept: Vec::new(),
        own: Vec::new(),
        numbers: 0,
        cells: Cells::after(tree.var_count()),
        heard: FxHashMap::default(),
        told,
        word: around.widths().address,
        edit: Editor::new(tree),
        entry,
        around,
    };
    pass.gather();
    pass.choose();
    pass.retype();
    pass.edit.keep();
}

/// What a cast of an address counts, where another one counts half of that.
const CAST: i32 = 2;

/// What is the address of an address and so on leads to a number at last, after
/// no more than so many steps. Nobody can read a longer way.
const DEEPEST: usize = 4;

/// What is known of the variables that hold the same addresses.
#[derive(Clone, Copy)]
struct Known {
    /// The one that stands for them all, or one that is nearer to it.
    above: VarId,
    /// Whether something is read or written at such an address.
    is_address: bool,
    /// Whether one is used as only a number can be.
    is_number: bool,
    /// Whether this variable may get another type.
    is_free: bool,
    /// What is read and written there.
    reach: Reach,
    /// The type of what is there, once it is chosen.
    to: Option<Ty>,
}

impl Known {
    /// What is known of a variable that `above` stands for at first.
    const fn under(above: VarId) -> Self {
        Self {
            above,
            is_address: false,
            is_number: false,
            is_free: false,
            reach: Reach::NOTHING,
            to: None,
        }
    }
}

/// What is done with an address.
#[derive(Clone, Copy, PartialEq, Eq)]
enum Way {
    /// What has this type is read or written there.
    Reached(Ty),
    /// A function takes or gives it as the address of what has this type, or of
    /// anything, where that is `void`.
    Taken(Ty),
    /// It goes where an address of any type does, and a number too.
    Handed,
    /// It is worked with as only a number is.
    Worked,
    /// It comes from or goes to where a number is.
    Passed,
}

/// One use of what a variable holds.
#[derive(Clone, Copy)]
struct Use {
    /// The variable, and later the one that stands for all that hold the same.
    var: VarId,
    /// What reads it.
    read: ExprId,
    /// The address that is worked out from it, by adding numbers to it.
    value: ExprId,
    /// What every number of bytes added on the way is a multiple of.
    step: u64,
    /// How many bytes further on it is. None where that is not known.
    offset: Option<i64>,
    way: Way,
    /// What is kept there, where that may be an address too.
    cell: Option<VarId>,
}

impl Use {
    /// The use of what an expression gives, as it is.
    const fn of(var: VarId, value: ExprId, way: Way) -> Self {
        Self {
            var,
            read: value,
            value,
            step: 0,
            offset: Some(0),
            way,
            cell: None,
        }
    }

    /// Whether it needs a number where the variable is the address of things of
    /// so many bytes: nothing else is a part of one away, and nothing at all is
    /// away from what has no size.
    fn is_number(&self, size: Option<u64>) -> bool {
        let is_whole = |size| self.step.is_multiple_of(size);
        self.way == Way::Worked || self.step != 0 && !size.is_some_and(is_whole)
    }
}

/// Put uses in the order of their variables, of which there are so many, and
/// those of one as they were. Gives where those of each start, and the end.
fn by_var(uses: &mut Vec<Use>, vars: usize) -> Vec<usize> {
    let mut starts = vec![0; vars + 1];
    for used in &*uses {
        starts[used.var.index() + 1] += 1;
    }
    for var in 0..vars {
        starts[var + 1] += starts[var];
    }
    let (mut next, mut order) = (starts.clone(), vec![0; uses.len()]);
    for (at, used) in uses.iter().enumerate() {
        let place = &mut next[used.var.index()];
        order[*place] = at;
        *place += 1;
    }
    *uses = order.into_iter().map(|at| uses[at]).collect();
    starts
}

struct Pointers<'t> {
    edit: Editor<'t>,
    /// Where the function begins.
    entry: u64,
    around: &'t dyn Around,
    /// What its callers were told that the function takes and gives.
    told: Option<Declared>,
    /// How many bits an address has.
    word: u32,
    /// What is known of each variable, by its place in the tree.
    known: Vec<Known>,
    /// Whether each is an address, once all plain uses were seen. None where
    /// they do not tell.
    sure: Vec<Option<bool>>,
    uses: Vec<Use>,
    /// The uses that say something only once more is known of others.
    waiting: Vec<Use>,
    /// What variables are set to that may be a number.
    sets: Vec<(VarId, ExprId)>,
    /// Two that hold addresses in the same thing, so many bytes from each
    /// other.
    apart: Vec<(VarId, VarId, u64)>,
    /// What the function gives at each way out, where all of it may be an
    /// address.
    given: Vec<ExprId>,
    /// A variable that it gives there.
    gives: Option<VarId>,
    /// What sets memory to an address, or a variable to one from there.
    kept: Vec<ExprId>,
    /// The structures that were made of what uses say, each with the variable
    /// that stands for those that hold its address.
    own: Vec<(VarId, Ty)>,
    /// How many structures the function has of its own.
    numbers: u32,
    cells: Cells,
    /// What others say that is kept at an address is the address of.
    heard: FxHashMap<VarId, SmallVec<[Ty; 2]>>,
}

/// What the variables are the addresses of.
impl Pointers<'_> {
    /// Choose the type of what is at the addresses that each variable holds,
    /// once that of what is at those that are kept there is chosen.
    fn choose(&mut self) {
        self.join_apart();
        self.hear();
        self.numbers = self.edit.tree.last_layout(self.entry);
        let mut uses = std::mem::take(&mut self.uses);
        for used in &mut uses {
            used.var = self.root(used.var);
            used.cell = used.cell.map(|cell| self.root(cell));
        }
        let starts = by_var(&mut uses, self.known.len());
        for var in self.inner_first() {
            let own = starts[var.index()]..starts[var.index() + 1];
            if !own.is_empty() {
                self.look_inside(&mut uses[own.clone()]);
                self.known[var.index()].to = self.best(&uses[own]);
            }
        }
        self.choose_told();
        self.tell_own();
        self.look_inside(&mut uses);
        self.uses = uses;
    }

    /// Say of each use what is kept there, where that is known by now to be the
    /// address of something.
    fn look_inside(&mut self, uses: &mut [Use]) {
        for used in uses {
            let to = used.cell.and_then(|cell| self.known_of(cell).to);
            if let Some(to) = to.filter(|to| !self.is_deep(*to)) {
                used.way = Way::Reached(self.edit.tree.types.pointer(to));
            }
        }
    }

    /// Whether a type is the address of an address, and so on, for too many
    /// steps.
    fn is_deep(&self, to: Ty) -> bool {
        let types = &self.edit.tree.types;
        let mut steps = 1..DEEPEST;
        steps.try_fold(to, |to, _| types.pointee(to)).is_some()
    }

    /// The type that most casts go with, by all uses of some variables. None
    /// where more would come than go.
    fn best(&mut self, uses: &[Use]) -> Option<Ty> {
        let count = match self.edit.tree.types.get(self.held(uses[0].var)) {
            Type::Array(_, count) => Some(count),
            _ => None,
        };
        // Where two save as much, the one is taken that is asked for first.
        let heard = self.heard.get(&uses[0].var);
        let mut asked = heard.cloned().unwrap_or_default();
        for used in uses {
            if let Way::Reached(to) | Way::Taken(to) = used.way
                && !asked.contains(&to)
            {
                asked.push(to);
            }
        }
        // Nothing is there: most variables are numbers.
        if asked.is_empty() {
            return count.map(|_| Ty::BYTE);
        }
        // A variable that is an address says more as one, and an array is one of
        // bytes already.
        let least = count.map_or(0, |_| self.saved(uses, Ty::BYTE, count) + 1);
        let saved = asked.iter().rev();
        let saved = saved.map(|to| (self.saved(uses, *to, count), *to));
        let best = saved.max_by_key(|(saved, _)| *saved);
        let best = best.filter(|(saved, _)| *saved >= least);
        let own = match count {
            None => self.own_structure(uses, best.map_or(0, |(saved, _)| saved)),
            Some(count) => {
                let least = best.map_or(least - 1, |(saved, _)| saved);
                self.object(uses, least, count)
            }
        };
        // Its bytes are elements of an array as well: `x[8]`.
        let own = own.or_else(|| best.map(|(_, to)| to));
        own.or(count.map(|_| Ty::BYTE))
    }

    /// How many casts fewer there are, each counted as [`CAST`], where a variable
    /// is the address of what has type `to`, or an array of so many bytes is one
    /// of that type.
    ///
    /// Where an array is worked with as a number it has a cast already.
    fn saved(&self, uses: &[Use], to: Ty, count: Option<u64>) -> i32 {
        if let Some(layout) = self.edit.tree.layout(to).filter(|_| count.is_none()) {
            return self.saved_in(uses, to, &layout.parts);
        }
        let size = self.size_of(to);
        let is_whole = |count: u64| size.is_some_and(|size| count.is_multiple_of(size));
        if count.is_some_and(|count| !is_whole(count)) {
            return i32::MIN;
        }
        let cost = if count.is_none() { CAST } else { 0 };
        let each = uses.iter().map(|used| match used.way {
            _ if used.is_number(size) => -cost,
            // What is there leads on to the same: no number is the address of
            // itself.
            Way::Reached(there) if used.cell == Some(used.var) => self.reaches(to, there) / 2,
            Way::Reached(there) => self.reaches(to, there),
            Way::Taken(there) if self.goes_for(to, there) => CAST,
            Way::Passed => -cost,
            Way::Taken(_) | Way::Handed | Way::Worked => 0,
        });
        each.sum()
    }

    /// What it saves to read or set what has one type at the address of what
    /// has another. A number with the other sign is cast itself then.
    fn reaches(&self, to: Ty, there: Ty) -> i32 {
        if self.is_same(to, there) {
            CAST
        } else if self.holds(to, there) {
            CAST / 2
        } else {
            0
        }
    }

    /// Whether what holds one type can hold the other with no more than a cast
    /// of that: both are whole numbers or addresses, of as many bits.
    fn holds(&self, one: Ty, other: Ty) -> bool {
        let types = &self.edit.tree.types;
        let bits = |ty| match types.get(types.bare(ty)) {
            Type::Int { bits, .. } => Some(bits),
            Type::Pointer(_) => Some(self.word),
            _ => None,
        };
        bits(one).is_some() && bits(one) == bits(other) || self.is_same(one, other)
    }

    /// How many bytes what has a type takes. None where that is not known.
    fn size_of(&self, ty: Ty) -> Option<u64> {
        let types = &self.edit.tree.types;
        match types.get(types.bare(ty)) {
            Type::Pointer(_) => Some(u64::from(self.word / 8)),
            _ => types.bare(ty).bytes().map(u64::from),
        }
    }

    /// Whether two types are the same but for their names.
    fn is_same(&self, one: Ty, other: Ty) -> bool {
        let types = &self.edit.tree.types;
        one == other || types.bare(one) != Ty::VOID && types.bare(one) == types.bare(other)
    }

    /// Whether two types are the same, or whole numbers of as many bits.
    fn is_as_wide(&self, one: Ty, other: Ty) -> bool {
        let bits = |ty| self.edit.tree.types.bare(ty).whole().map(|(bits, _)| bits);
        bits(one).is_some() && bits(one) == bits(other) || self.is_same(one, other)
    }

    /// Whether the address of what has one type goes where that of another
    /// does without a cast: C asks only for as many bits.
    fn goes_for(&self, to: Ty, wanted: Ty) -> bool {
        wanted == Ty::VOID || self.is_as_wide(to, wanted)
    }

    /// What is known of a variable, and of all that hold the same addresses.
    fn known_of(&mut self, var: VarId) -> &mut Known {
        let root = self.root(var);
        &mut self.known[root.index()]
    }

    /// The variable that stands for one.
    fn root(&mut self, mut var: VarId) -> VarId {
        while self.known[var.index()].above != var {
            let next = self.known[var.index()].above;
            // The way is half as long the next time.
            self.known[var.index()].above = self.known[next.index()].above;
            var = next;
        }
        var
    }
}
