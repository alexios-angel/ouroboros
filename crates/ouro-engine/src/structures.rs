//! The structures of a program: which functions get the same kind of thing, and
//! what that looks like.
//!
//! No instruction says that two addresses are of the same kind of thing. But two
//! things tell a lot. The methods of a class with virtual functions have to do
//! with its table of them, and neighbours in the program that use the same
//! fields mostly do so with the same thing. What neither of the two speaks for
//! has no structure here: one that is wrong would be a lie in the C.
//!
//! | Module    | What it does                                                |
//! |-----------|-------------------------------------------------------------|
//! | `deeds`   | what each function does with the object that it gets        |
//! | `classes` | whose method a function is, by the tables it has to do with |
//! | `family`  | which class comes from which                                |
//! | `groups`  | neighbours that use the same fields                         |
//! | `layout`  | which fields a kind of thing has                            |

use ouro_tree::{Field, Kind, Structure, There};

use crate::ground::Ground;
use crate::maker::Look;

mod classes;
mod deeds;
mod family;
mod groups;
mod layout;

use classes::Classes;
use deeds::Deeds;
use groups::{Group, groups};

/// The structures of a program.
#[derive(Default)]
pub(crate) struct Structures {
    all: Vec<Structure>,
    /// The numbers of those that arguments point at, each with the number of the
    /// function and the place of the argument before it, in order.
    takes: Vec<((usize, u32), u32)>,
}

impl Structures {
    /// What all functions of a program tell.
    pub fn told_by(looks: &[Option<Look>], ground: &Ground<'_>) -> Self {
        let deeds = Deeds { ground, looks };
        let classes = Classes::told_by_tables(deeds);
        let mut structures = Self::default();
        for (number, group) in groups(deeds, &classes).iter().enumerate() {
            let is_class = number < classes.count;
            let Some(fields) = fields(group, is_class.then(|| deeds.word())) else {
                continue;
            };
            let number = structures.all.len() as u32;
            let taken = |one: &usize| ((*one, deeds.object(*one).into()), number);
            structures.takes.extend(group.functions.iter().map(taken));
            let lowest = ground.functions.starts()[group.functions[0]];
            structures.all.push(Structure {
                name: format!("s_{lowest:08x}").into(),
                size: None,
                fields,
            });
        }
        structures.takes.sort_unstable();
        structures
    }

    /// The structure with a number.
    pub fn get(&self, number: u32) -> Option<&Structure> {
        self.all.get(number as usize)
    }

    /// What an argument of a function points at, by the number of the function
    /// and its place among the arguments.
    pub fn taken(&self, function: usize, index: u32) -> Option<There> {
        let (takes, argument) = (&self.takes, (function, index));
        let at = takes.binary_search_by_key(&argument, |one| one.0).ok()?;
        Some(There::Structure(takes[at].1))
    }
}

/// The fields of what a group of functions uses, which begins with the address
/// of a table of virtual functions if that has so many bytes. None where too
/// little is known of it.
fn fields(group: &Group, table: Option<u32>) -> Option<Vec<Field>> {
    let mut fields = group.layout.rows();
    let Some(word) = table else {
        return (group.functions.len() > 1 && fields.len() > 1).then_some(fields);
    };
    if group.functions.is_empty() {
        return None;
    }
    fields.retain(|field| field.place >= word);
    let table = Field {
        place: 0,
        width: word,
        kind: Kind::Address(There::Functions),
        name: Some("vtable".into()),
    };
    fields.insert(0, table);
    Some(fields)
}

#[cfg(test)]
mod tests {
    use ouro_core::Opcode::{Call, Copy, IntAdd, IntSub, Load, Return, Store};
    use ouro_sleigh::pcode::PcodeOp;

    use super::layout::Place;
    use super::*;
    use crate::ground::Functions;
    use crate::maker::Maker;
    use crate::testing::{CODE, CONSTANTS, ground, op, put};

    type Code = Vec<Vec<PcodeOp>>;

    /// How many bytes each table has room for.
    const ROOM: usize = 0x20;

    /// Where the function with a number starts.
    const fn start(function: usize) -> u64 {
        CODE + 0x100 * function as u64
    }

    /// The structures of a program with these tables of functions, each named
    /// by its number, and with functions that have this code.
    fn told(tables: &[&[usize]], code: &[Code]) -> Structures {
        let mut constants = vec![0; ROOM * tables.len()];
        for (room, table) in constants.chunks_mut(ROOM).zip(tables) {
            for (word, function) in room.chunks_mut(8).zip(*table) {
                word.copy_from_slice(&start(*function).to_le_bytes());
            }
        }
        let mut ground = ground(&constants);
        ground.functions = Functions::new((0..code.len()).map(start).collect());
        let code = code.iter().enumerate();
        let code: Vec<_> = code.map(|one| (start(one.0), one.1.as_slice())).collect();
        put(&ground, &code);
        let mut maker = Maker::default();
        let looks = code.iter().map(|one| (one.0, maker.look(one.0, &ground)));
        let looks: Vec<_> = looks.collect();
        ground.learn_names(&looks);
        let looks = looks.into_iter().map(|one| Some(one.1));
        Structures::told_by(&looks.collect::<Vec<_>>(), &ground)
    }

    /// Where a table is.
    const fn place(table: usize) -> u64 {
        CONSTANTS + (ROOM * table) as u64
    }

    /// Put the address of a table so many bytes into what register 18 points
    /// at.
    fn puts(table: usize, more: u32) -> Vec<PcodeOp> {
        vec![
            op(IntAdd, "u0:8", &format!("r18:8 #{more:x}:8")),
            op(Store, "", &format!("#3:4 u0:8 #{:x}:8", place(table))),
        ]
    }

    /// Read a field of what the first argument points at.
    fn reads(start: u32, width: u32) -> Vec<PcodeOp> {
        vec![
            op(IntAdd, "u0:8", &format!("r38:8 #{start:x}:8")),
            op(Load, &format!("r8:{width}"), "#3:4 u0:8"),
        ]
    }

    /// Many fields, so that all others are rare.
    fn others() -> Code {
        let fields: Vec<_> = (0..300).map(|field| reads(0x100 + 8 * field, 8)).collect();
        function(&fields)
    }

    /// Call a function with what lies so many bytes into what register 18
    /// points at, and with that itself for a second argument.
    fn calls(function: usize, more: u32) -> Vec<PcodeOp> {
        vec![
            op(IntAdd, "r38:8", &format!("r18:8 #{more:x}:8")),
            op(Copy, "r30:8", "r18:8"),
            op(IntSub, "r20:8", "r20:8 #8:8"),
            op(Store, "", "#3:4 r20:8 #1004:8"),
            op(Call, "", &format!("@{:x}:8", start(function))),
        ]
    }

    /// A function that does this.
    fn function(steps: &[Vec<PcodeOp>]) -> Code {
        let mut code = vec![vec![op(Copy, "r18:8", "r38:8")]];
        code.extend_from_slice(steps);
        code.push(vec![op(Return, "", "r0:8")]);
        code
    }

    /// The structure that an argument of each function points at.
    fn taken(structures: &Structures, code: &[Code], index: u32) -> Vec<Option<u32>> {
        let number = |function| match structures.taken(function, index)? {
            There::Structure(number) => Some(number),
            other => panic!("{other:?}"),
        };
        (0..code.len()).map(number).collect()
    }

    /// Where the fields of a structure are, and how wide.
    fn places(structures: &Structures, number: u32) -> Vec<(u32, u32)> {
        let fields = structures.get(number).unwrap().fields.iter();
        fields.map(|field| (field.place, field.width)).collect()
    }

    #[test]
    fn who_has_to_do_with_a_table_gets_an_object_of_its_class() {
        let code = [
            function(&[puts(0, 0), reads(8, 4)]),
            function(&[reads(0x10, 8), reads(4, 4)]),
            function(&[]),
        ];
        let structures = told(&[&[1]], &code);
        assert_eq!(taken(&structures, &code, 0), [Some(0), Some(0), None]);
        let structure = structures.get(0).unwrap();
        assert_eq!(&*structure.name, "s_00001000");
        let first = &structure.fields[0];
        assert_eq!(first.kind, Kind::Address(There::Functions));
        assert_eq!(first.name.as_deref(), Some("vtable"));
        // The four bytes from 4 on are part of the address of the table.
        assert_eq!(places(&structures, 0), [(0, 8), (8, 4), (0x10, 8)]);
        assert!(structures.get(1).is_none());
    }

    #[test]
    fn who_gives_an_object_gets_its_own_after_the_place_for_that() {
        let code = [
            function(&[puts(0, 0)]),
            vec![
                vec![op(Store, "", "#3:4 r38:8 #0:8")],
                vec![
                    op(IntAdd, "u0:8", "r30:8 #10:8"),
                    op(Load, "r8:4", "#3:4 u0:8"),
                ],
                vec![op(Copy, "r0:8", "r38:8")],
                vec![op(Return, "", "r0:8")],
            ],
        ];
        let structures = told(&[&[1]], &code);
        assert_eq!(taken(&structures, &code, 0), [Some(0), None]);
        assert_eq!(taken(&structures, &code, 1), [None, Some(0)]);
        assert_eq!(places(&structures, 0), [(0, 8), (0x10, 4)]);
    }

    #[test]
    fn a_table_ends_where_code_names_something_else() {
        let code = [
            function(&[puts(0, 0)]),
            function(&[]),
            // This only takes the address of what comes right after the table.
            function(&[vec![op(Copy, "r8:8", &format!("#{:x}:8", place(1)))]]),
            function(&[]),
        ];
        let structures = told(&[&[1, 1, 1, 1], &[3]], &code);
        let first = taken(&structures, &code, 0);
        assert_eq!(first, [Some(0), Some(0), None, None]);
    }

    #[test]
    fn a_later_table_may_have_an_earlier_function() {
        let code = [
            function(&[puts(0, 0)]),
            function(&[puts(1, 0)]),
            function(&[]),
            function(&[]),
        ];
        let structures = told(&[&[3], &[2]], &code);
        let wanted = [0, 1, 1, 0].map(Some);
        assert_eq!(taken(&structures, &code, 0), wanted);
    }

    #[test]
    fn what_stands_in_many_tables_is_of_the_class_they_all_come_from() {
        let code = [
            // There are objects of two other classes in this one.
            function(&[puts(0, 0), puts(3, 8), puts(4, 0x10)]),
            function(&[]),
            function(&[]),
            function(&[]),
            // One that comes from the first makes that first.
            function(&[calls(0, 0), puts(1, 0)]),
            // One that does so itself.
            function(&[puts(0, 0), puts(5, 0)]),
            // One that ends what comes from it leaves that for the last.
            function(&[puts(2, 0), puts(0, 0)]),
            // Nothing says what the other two classes have in common: an object
            // of one has one of the other in it.
            function(&[]),
            function(&[puts(3, 0), calls(9, 8)]),
            function(&[puts(4, 0)]),
        ];
        // The fourth table ends only where the fifth begins.
        let tables: [&[usize]; 6] = [&[1, 2], &[1, 3], &[1, 6], &[7, 8, 8, 8], &[7, 9], &[1]];
        let structures = told(&tables, &code);
        let mut wanted = [0, 0, 0, 1, 1, 5, 2, 0, 3, 4].map(Some);
        wanted[7] = None;
        assert_eq!(taken(&structures, &code, 0), wanted);
    }

    #[test]
    fn a_neighbour_with_the_fields_of_a_class_is_a_method_of_it() {
        let rare = [reads(0x48, 4), reads(0x50, 8), reads(0x58, 2)];
        let code = [
            function(&[puts(0, 0)]),
            function(&rare),
            // Only this one says that they are fields of the class.
            function(&rare),
            others(),
        ];
        let structures = told(&[&[2]], &code);
        let first = taken(&structures, &code, 0);
        assert_eq!(first, [Some(0), Some(0), Some(0), None]);
    }

    #[test]
    fn a_structure_has_two_fields_or_a_table() {
        let count = |starts: &[i32], table| {
            let places = starts.iter().map(|start| (Place::new(*start, 8), false));
            let mut group = Group::default();
            group.functions.extend([0, 1]);
            group.layout.add(&places.collect::<Vec<_>>());
            fields(&group, table).map(|fields| fields.len())
        };
        assert_eq!(count(&[0x48], None), None);
        assert_eq!(count(&[0x48, 0x50], None), Some(2));
        assert_eq!(count(&[], Some(8)), Some(1));
    }

    #[test]
    fn neighbours_with_the_same_rare_fields_get_the_same_thing() {
        let nothing = || function(&[]);
        let rare = [reads(0x48, 4), reads(0x50, 8), reads(0x58, 2)];
        let code = [
            function(&rare),
            function(&[reads(0x10, 8)]),
            function(&[&rare[..], &[reads(0x60, 1)]].concat()),
            nothing(),
            nothing(),
            nothing(),
            nothing(),
            // This is too far away.
            function(&rare),
            others(),
        ];
        let structures = told(&[], &code);
        let mut wanted = vec![None; code.len()];
        (wanted[0], wanted[2]) = (Some(0), Some(0));
        assert_eq!(taken(&structures, &code, 0), wanted);
        let all = [(0x48, 4), (0x50, 8), (0x58, 2), (0x60, 1)];
        assert_eq!(places(&structures, 0), all);
    }
}
