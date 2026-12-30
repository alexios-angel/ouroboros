//! What the symbols of a program say of its files.
//!
//! Most programs that are given to others have none. One that still has them
//! says of many functions, and of much data, which source file they came from.
//! And who uses what a file keeps for itself is of that file too.

use ouro_program::Origin;

use crate::Facts;
use crate::data::Use;
use crate::links::{Found, OTHER_SOURCE, SAME_SOURCE};
use crate::order::Order;
use crate::source_name::name_in_symbol;

/// The place of a function, and the number of the source file it is from.
pub(crate) type Known = (u32, u32);

/// The functions whose source file is sure, by their places.
pub(crate) fn known(facts: &Facts<'_>, order: &Order, uses: &[Use]) -> Vec<Known> {
    let origins = origins(facts, facts.starts.iter().copied());
    let own = |origin: Option<Origin>| Some(origin.filter(|origin| origin.is_own)?.file);
    let functions = (0..).zip(&origins);
    let functions =
        functions.filter_map(|(number, origin)| Some((order.place_of(number)?, (*origin)?.file)));
    let calls = facts.calls.iter().filter_map(|(caller, called)| {
        Some((order.place_of(*caller)?, own(origins[*called as usize])?))
    });
    let used = self::origins(facts, uses.iter().map(|(address, _)| *address));
    let used = uses.iter().zip(used);
    let used = used.filter_map(|((_, place), origin)| Some((*place, own(origin)?)));
    let mut known: Vec<Known> = functions.chain(calls).chain(used).collect();
    known.sort_unstable();
    known.dedup();
    // One that has to do with two files is of none for sure.
    let places = known.chunk_by(|one, other| one.0 == other.0);
    places
        .filter_map(|files| (files.len() == 1).then_some(files[0]))
        .collect()
}

/// Where what is at each address came from. The addresses rise.
fn origins(facts: &Facts<'_>, addresses: impl Iterator<Item = u64>) -> Vec<Option<Origin>> {
    let files = facts.program.source_files().iter();
    let is_source: Vec<bool> = files.map(|name| name_in_symbol(name).is_some()).collect();
    let origins = facts.program.origins().iter();
    let mut origins = origins
        .filter(|(_, origin)| is_source[origin.file as usize])
        .peekable();
    let origin_at = |address| {
        while origins.next_if(|(at, _)| *at < address).is_some() {}
        let (_, origin) = origins.peek().filter(|(at, _)| *at == address)?;
        Some(*origin)
    };
    addresses.map(origin_at).collect()
}

/// Link each of them to the one before it.
pub(crate) fn join(known: &[Known], found: &mut Found) {
    for two in known.windows(2) {
        let is_same = two[0].1 == two[1].1;
        let row = if is_same { SAME_SOURCE } else { OTHER_SOURCE };
        found.join(row, two[0].0, two[1].0);
    }
}

/// Add the borders among `begins` that stand between two source files to those
/// that are sure.
pub(crate) fn mark(known: &[Known], begins: &[bool], sure: &mut [bool]) {
    for two in known.windows(2).filter(|two| two[0].1 != two[1].1) {
        for place in two[0].0 as usize + 1..=two[1].0 as usize {
            sure[place] |= begins[place];
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::starts::Starts;
    use crate::tests::CORPUS;
    use ouro_program::Program;

    const FUNCTIONS: [&str; 5] = [
        "malloc_printerr",
        "strlen_ifunc",
        "malloc",
        "__free",
        "exit",
    ];

    /// Which of these functions are of which file for sure, by these calls and
    /// uses of data.
    fn sure(calls: &[[&str; 2]], uses: &[[&str; 2]]) -> Vec<String> {
        let bytes = std::fs::read(format!("{CORPUS}/elf-x86_64/basic.static")).unwrap();
        let program = &Program::read(&bytes).unwrap();
        let at = |name: &str| program.names().find(|named| named.1 == name).unwrap().0;
        let mut starts = FUNCTIONS.map(at);
        starts.sort_unstable();
        let number = |name| starts.binary_search(&at(name)).unwrap() as u32;
        let calls: Vec<_> = calls.iter().map(|two| two.map(number).into()).collect();
        let facts = Facts {
            program,
            starts: &starts,
            calls: &calls,
            refers: &[],
        };
        let order = Order::of(&facts, &Starts::new(&starts));
        let uses = uses.iter();
        let uses = uses.map(|[user, data]| (at(data), order.place_of(number(user)).unwrap()));
        let mut uses: Vec<Use> = uses.collect();
        uses.sort_unstable();
        let told = known(&facts, &order, &uses).into_iter();
        let told = told.map(|(place, file)| {
            let function = order.functions[place as usize] as usize;
            let function = program.name_at(starts[function]).unwrap();
            format!("{function} {}", program.source_files()[file as usize])
        });
        let mut told: Vec<String> = told.collect();
        told.sort();
        told
    }

    #[test]
    fn who_uses_what_a_file_keeps_is_from_it() {
        let themselves = ["malloc_printerr malloc.o", "strlen_ifunc strlen.o"];
        assert_eq!(sure(&[], &[]), themselves);
        // All may call `malloc`, and what is behind `strlen_ifunc` as `strlen`.
        let calls = [["exit", "malloc"], ["exit", "strlen_ifunc"]];
        assert_eq!(sure(&calls, &[]), themselves);
        let calls = [
            ["malloc", "malloc_printerr"],
            ["malloc_printerr", "malloc_printerr"],
        ];
        let uses = [["__free", "main_arena"]];
        let wanted = [
            "__free malloc.o",
            "malloc malloc.o",
            "malloc_printerr malloc.o",
            "strlen_ifunc strlen.o",
        ];
        assert_eq!(sure(&calls, &uses), wanted);
        // The data of two files: at least one symbol is wrong.
        let uses = [["__free", "main_arena"], ["__free", "initial"]];
        assert_eq!(sure(&[], &uses), themselves);
    }

    #[test]
    fn what_was_compiled_from_many_files_tells_none() {
        let bytes = std::fs::read(format!("{CORPUS}/lang-elf-x86_64/shapes.rs.O1")).unwrap();
        let program = &Program::read(&bytes).unwrap();
        let of_many =
            |origin: &Origin| program.source_files()[origin.file as usize].contains("-cgu.");
        let mut origins = program.origins().iter();
        let (function, _) = origins.find(|(_, origin)| of_many(origin)).unwrap();
        let facts = Facts {
            program,
            starts: &[*function],
            calls: &[],
            refers: &[],
        };
        let order = Order::of(&facts, &Starts::new(facts.starts));
        assert_eq!(known(&facts, &order, &[]), []);
    }

    #[test]
    fn known_functions_are_linked_in_their_order() {
        let mut found = Found::new(12);
        let known = [(1, 7), (3, 7), (4, 2), (9, 7)];
        join(&known, &mut found);
        let wanted = [
            (1, 3, SAME_SOURCE),
            (3, 4, OTHER_SOURCE),
            (4, 9, OTHER_SOURCE),
        ];
        assert_eq!(found.told(), wanted);
        // The borders at the second and the third place are within a file, and
        // nobody knows whether the one behind the last function is.
        let begins =
            |ends: &[usize]| -> Vec<bool> { (0..12).map(|place| ends.contains(&place)).collect() };
        let mut sure = begins(&[0, 5]);
        mark(&known, &begins(&[0, 2, 3, 4, 6, 10]), &mut sure);
        assert_eq!(sure, begins(&[0, 4, 5, 6]));
    }
}
