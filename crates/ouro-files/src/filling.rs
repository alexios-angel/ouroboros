//! What stands between the functions.
//!
//! An assembler fills the space between two functions of an object file in its
//! own way, and a linker that between two object files in another. Which is
//! which, a program tells itself by the borders that are sure.

use std::iter::once;

use rustc_hash::FxHashMap;

use crate::Facts;
use crate::order::Order;
use crate::starts::Starts;
use crate::weigh::STEADY;

/// A long space is no filling.
const NONE: u64 = u64::MAX;

/// What the filling says for a border before each place.
pub(crate) fn weights(facts: &Facts<'_>, starts: &Starts<'_>, order: &Order) -> Vec<f32> {
    let fillings = fillings(facts, starts);
    let functions = &order.functions[..order.count.saturating_sub(1)];
    let before = functions
        .iter()
        .map(|function| fillings[*function as usize]);
    let before: Vec<u64> = before.collect();
    let says = says(&before, order.begins.iter().skip(1));
    // Nothing is before the first.
    let weights = before.iter().map(|filling| says[filling]);
    once(0.0).chain(weights).take(order.count).collect()
}

/// What each kind of filling says for a border behind it, by those that are
/// sure.
fn says<'a>(fillings: &[u64], begins: impl Iterator<Item = &'a bool>) -> FxHashMap<u64, f32> {
    let mut seen: FxHashMap<u64, [u32; 2]> = FxHashMap::default();
    for (filling, begins) in fillings.iter().zip(begins) {
        let [all, borders] = seen.entry(*filling).or_default();
        *all += 1;
        *borders += u32::from(*begins);
    }
    let borders: u32 = seen.values().map(|[_, borders]| borders).sum();
    let share = f64::from(borders) / f64::from(fillings.len() as u32);
    let says = |[all, borders]: [u32; 2]| {
        let expected = f64::from(all) * share;
        ((f64::from(borders) + STEADY) / (expected + STEADY)).ln() as f32
    };
    let says = seen
        .into_iter()
        .map(|(filling, counts)| (filling, says(counts)));
    says.collect()
}

/// What stands behind each function: whether that is long, and its first four
/// bytes. Where nobody knows the end of a function, nothing does.
fn fillings(facts: &Facts<'_>, starts: &Starts<'_>) -> Vec<u64> {
    let mut fillings = vec![0; facts.starts.len()];
    for function in facts.program.functions() {
        let (Some(end), Some(number)) = (function.end, starts.number_at(function.address)) else {
            continue;
        };
        let next = facts.starts.get(number as usize + 1).copied();
        let space = next.unwrap_or(end).saturating_sub(end);
        fillings[number as usize] = filling(space, facts.program.bytes_at(end));
    }
    fillings
}

fn filling(space: u64, bytes: &[u8]) -> u64 {
    if space > 64 {
        return NONE;
    }
    let first = bytes.iter().take(space.min(4) as usize);
    let first = first.fold(0, |number, byte| number << 8 | u64::from(*byte));
    first << 1 | u64::from(space > 10)
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::tests::CORPUS;
    use ouro_program::Program;

    #[test]
    fn a_program_shows_how_its_linker_fills() {
        let bytes = std::fs::read(format!("{CORPUS}/elf-x86_64/basic.static")).unwrap();
        let program = Program::read(&bytes).unwrap();
        let sorted = program.functions().iter().map(|start| start.address);
        let facts = Facts {
            program: &program,
            starts: &sorted.collect::<Vec<_>>(),
            calls: &[],
            refers: &[],
        };
        let starts = Starts::new(facts.starts);
        let order = Order::of(&facts, &starts);
        let weights = weights(&facts, &starts, &order);
        // The mean of those before a sure border, and of all others.
        let mean = |is_border: bool| {
            let weights = weights.iter().zip(&order.begins);
            let chosen = weights.filter(|(_, border)| **border == is_border);
            let chosen: Vec<f32> = chosen.map(|(weight, _)| *weight).collect();
            chosen.iter().sum::<f32>() / f32::from(chosen.len() as u16)
        };
        assert!(mean(true) > 0.2, "{}", mean(true));
        assert!(mean(false) < 0.0, "{}", mean(false));
    }

    #[test]
    fn a_filling_is_told_by_its_length_and_how_it_begins() {
        let bytes = [0x66, 0x90, 1, 2, 3];
        assert_eq!(filling(0, &bytes), 0);
        assert_eq!(filling(2, &bytes), 0x6690 << 1);
        assert_eq!(filling(10, &bytes), 0x6690_0102 << 1);
        assert_eq!(filling(11, &bytes), 0x6690_0102 << 1 | 1);
        assert_eq!(filling(64, &bytes[..1]), 0x66 << 1 | 1);
        assert_eq!(filling(65, &bytes), NONE);
    }
}
