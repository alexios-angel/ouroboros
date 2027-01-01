//! Takes a result away that is none on some way out of a function.
//!
//! A function written with no `return` on one of its ways leaves the result
//! register there as its caller had it, and so gives nothing: what the other
//! ways leave in that register is what a call or a sum happened to put there.
//! So does one that sets only the low byte of the register, for a test of its
//! own, and one that leaves there an `int` of one call and a pointer of
//! another. [`heritage`](crate::heritage()) takes a function to give a result
//! where any way sets one. Here it gives none, as long as nobody is seen to
//! read it. Who sees a caller that does says so
//! ([`Known::is_result_read`]), and has the function done again.

use std::collections::BTreeSet;

use ouro_core::Opcode::{IntSExt, IntZExt, Piece, SubPiece};
use rustc_hash::FxHashSet;

use crate::Stop;
use crate::function::{Def, Function, OpId, ValueId};
use crate::heritage::simplify_once;
use crate::inputs::{inputs_of, sides};
use crate::kinds::{High, Kind, Pcode, sorts};
use crate::known::{Context, Known};
use crate::pairs::Second;
use crate::place::Place;
use crate::prototype::Signature;
use crate::widths::signature_of;

/// Where the function of the program is entered that a call goes to.
fn callee(function: &Function, call: OpId, known: &dyn Known) -> Option<u64> {
    match &function[call].kind {
        Kind::High(High::Call { callee, .. }) => known.function_named(callee),
        Kind::Pcode(Pcode::Call { target, .. }) => known.function_at(*target).map(|_| *target),
        _ => None,
    }
}

/// The program's functions whose result is read where they are called, each by
/// where it is entered.
fn read_results(function: &Function, known: &dyn Known) -> BTreeSet<u64> {
    let calls = function.all_of(sorts::CALLS).into_iter().filter(|call| {
        let mut results = function.results(*call);
        results.next().is_some_and(|value| function.is_read(value))
    });
    calls
        .filter_map(|call| callee(function, call, known))
        .collect()
}

/// `values`, and what may arrive as one of them: for an argument of a block,
/// what the branches to it hand on.
pub(crate) fn sources(function: &Function, mut values: Vec<ValueId>) -> Result<Vec<ValueId>, Stop> {
    let mut seen: FxHashSet<_> = values.iter().copied().collect();
    let mut at = 0;
    while let Some(value) = values.get(at).copied() {
        at += 1;
        if let Def::Argument { block, index } = function[value].def {
            let coming = function.arriving(block, index)?.into_iter();
            values.extend(coming.filter(|value| seen.insert(*value)));
        }
    }
    Ok(values)
}

/// Whether a value is the upper part of another with a new low part, as
/// setting a byte of a register leaves it.
fn is_partly_set(function: &Function, value: ValueId) -> Result<bool, Stop> {
    let halves = sides(function, value, Piece)?;
    Ok(halves.is_some_and(|(high, _)| inputs_of(function, high, SubPiece).is_some()))
}

/// What the ways out of a function may give back.
pub(crate) fn given_back(function: &Function) -> Result<Vec<ValueId>, Stop> {
    let exits = function.exits().into_iter();
    let given = exits.filter_map(|exit| function[exit].operands.first().copied());
    sources(function, given.collect())
}

/// Whether some way out of the function gives back what `register`, the one
/// for a result, held as the function was called, or a part of what else it
/// held.
fn gives_leftover(function: &Function, register: Place) -> Result<bool, Stop> {
    let untouched = Kind::Pcode(Pcode::Input { varnode: register });
    for value in given_back(function)? {
        let maker = function.maker(value);
        if maker.is_some_and(|maker| function[maker].kind == untouched)
            || is_partly_set(function, value)?
        {
            return Ok(true);
        }
    }
    Ok(false)
}

impl Context<'_> {
    /// The register for a result, where leaving it as it was gives nothing
    /// back. None where the first argument comes in it: that is a result.
    fn result_register(&self) -> Option<Place> {
        let register = self.conventions.integer_result?;
        (!self.conventions.integers.contains(&register)).then_some(register)
    }

    /// Whether somebody reads what the function gives: a caller that was
    /// seen, one that nobody can see, or the system, for `main`.
    fn is_read(&self, function: &Function) -> bool {
        let (known, entry) = (self.known, self.entry);
        known.function_at(entry).is_none_or(|name| name == "main")
            || known.is_result_read(entry)
            || read_results(function, known).contains(&entry)
            || !known.is_only_called(entry)
    }

    /// Whether a value fills its register. None where that says nothing of how
    /// wide the result is: a number may be meant for any width.
    fn is_wide(&self, function: &Function, value: ValueId) -> Result<Option<bool>, Stop> {
        let Some(maker) = function.maker(value) else {
            return Ok(None);
        };
        let kind = &function[maker].kind;
        let size = function.size_of(value)?;
        let is_all = |callee: &Signature| callee.widened.is_none_or(|(width, _)| width >= size);
        Ok(match kind {
            Kind::Pcode(Pcode::Const { .. }) | Kind::Compute(IntZExt | IntSExt) => None,
            kind if kind.is_call() => signature_of(self.known, kind).map(is_all),
            _ => Some(true),
        })
    }

    /// Whether one way out leaves the few bytes that a call sets of the
    /// register, and another more than those. No type of C is both.
    fn gives_two_widths(&self, function: &Function) -> Result<bool, Stop> {
        let given = given_back(function)?.into_iter();
        let wide = given.map(|value| self.is_wide(function, value));
        let wide = wide.collect::<Result<Vec<_>, _>>()?;
        Ok(wide.contains(&Some(true)) && wide.contains(&Some(false)))
    }

    /// Whether what `signature` says the function gives is no result.
    fn gives_nothing(&self, function: &Function, signature: &Signature) -> Result<bool, Stop> {
        let is_whole = signature.real_result.is_none() && signature.second != Second::Pair;
        let register = self.result_register();
        match register.filter(|_| signature.returns && is_whole) {
            Some(register) => {
                let is_none =
                    gives_leftover(function, register)? || self.gives_two_widths(function)?;
                Ok(is_none && !self.is_read(function))
            }
            None => Ok(false),
        }
    }
}

impl Function {
    /// Take the result away that `signature` says the function has, where it
    /// is left over from before on some way out and nobody is seen to read it.
    ///
    /// Gives where the functions are entered that were found to give nothing,
    /// but whose result is read here. Those are to be done again.
    ///
    /// # Errors
    ///
    /// A [`Stop`], when a step cannot go on. The function is then of no more
    /// use.
    pub fn forget_leftover_result(
        &mut self,
        context: &Context<'_>,
        signature: &mut Signature,
    ) -> Result<Vec<u64>, Stop> {
        if context.gives_nothing(self, signature)? {
            for exit in self.exits() {
                self.set_operands(exit, &[]);
            }
            signature.returns = false;
            signature.gives_nothing = true;
            simplify_once(self)?;
        }
        let mut read = read_results(self, context.known);
        read.retain(|callee| context.known.gives_nothing(*callee));
        Ok(read.into_iter().collect())
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::conventions::Conventions;
    use crate::testing::{RAX, back, x86, x86_function};
    use crate::told::Told;

    /// The function at hand, and another one of the program.
    const ENTRY: u64 = 0x1000;
    const OTHER: u64 = 0x2000;

    /// A program of these two functions. Nothing but calls refers to them.
    fn two() -> Told<'static> {
        Told {
            functions: vec![(ENTRY, "f"), (OTHER, "other")],
            is_only_called: true,
            ..Told::default()
        }
    }

    /// `if (rdi) rax = 8; return rax;`, with `more` done first.
    fn sometimes(more: &str) -> String {
        format!(
            "{more}%t = \"pcode.bool\"(%rdi) : (i64) -> i1\n\
             cf.cond_br %t, ^one, ^two(%rax : i64)\n\
             ^one:\ncf.br ^two(%eight : i64)\n^two(%r: i64):\n{}",
            back(&["r"])
        )
    }

    /// A call of a function by its name, whose result is stored.
    fn call(name: &str) -> String {
        format!(
            "%c = \"high.call\"() <{{callee = \"{name}\"}}> : () -> i64\n\
             \"pcode.store\"(%rsi, %c) : (i64, i64) -> ()\n"
        )
    }

    /// What is found of a function that is taken to give a result: whether it
    /// gives one still, how many values it then returns, and whose results
    /// are to be given after all.
    fn found(body: &str, known: &Told<'_>, conventions: &Conventions) -> (bool, usize, Vec<u64>) {
        let mut function = x86_function(body);
        let mut signature = Signature {
            returns: true,
            ..Signature::default()
        };
        let context = Context {
            known,
            conventions,
            entry: ENTRY,
        };
        let read = function.forget_leftover_result(&context, &mut signature);
        assert_ne!(signature.returns, signature.gives_nothing);
        let [exit] = function.exits()[..] else {
            panic!("one way out")
        };
        (
            signature.returns,
            function[exit].operands.len(),
            read.unwrap(),
        )
    }

    #[test]
    fn what_is_left_over_on_some_way_out_is_no_result() {
        let program = two();
        assert_eq!(found(&sometimes(""), &program, &x86()), (false, 0, vec![]));
        // On every way something is put there.
        let always = sometimes("").replace("%rax", "%rdi");
        assert_eq!(found(&always, &program, &x86()), (true, 1, vec![]));
        // Its low byte is set, and the rest is as something else left it.
        let low_byte = "%u = \"pcode.subpiece\"(%rsi, %zero) : (i64, i32) -> i32\n\
                        %r = \"pcode.piece\"(%u, %zero) : (i32, i32) -> i64\n"
            .to_owned()
            + &back(&["r"]);
        assert_eq!(found(&low_byte, &program, &x86()), (false, 0, vec![]));
        let new = low_byte.replace("%u, %zero", "%zero, %u");
        assert_eq!(found(&new, &program, &x86()), (true, 1, vec![]));
    }

    /// `return rdi ? one : other;`, with the results of two calls.
    fn either(one: &str, other: &str) -> String {
        let call = |name, callee| {
            format!("%{name} = \"high.call\"() <{{callee = \"{callee}\"}}> : () -> i64\n")
        };
        let calls = call("a", one) + &call("b", other);
        let body = sometimes(&calls).replace("%rax", "%a");
        body.replace("%eight", "%b")
    }

    /// A program with functions that give an `int`, a whole register, and a
    /// number of 8 bytes.
    fn of_each_width() -> Told<'static> {
        let gives = |widened| Signature {
            returns: true,
            widened,
            ..Signature::default()
        };
        Told {
            signatures: vec![
                ("int", gives(Some((4, IntSExt)))),
                ("wide", gives(None)),
                ("size", gives(Some((8, IntZExt)))),
            ],
            ..two()
        }
    }

    #[test]
    fn what_one_call_left_and_a_wider_one_of_another_is_no_result() {
        let program = of_each_width();
        let gives = |body: &str, known: &Told<'_>| found(body, known, &x86()).0;
        assert!(!gives(&either("int", "wide"), &program));
        assert!(!gives(&either("int", "size"), &program));
        assert!(gives(&either("int", "int"), &program));
        assert!(gives(&either("wide", "size"), &program));
        assert!(gives(&either("int", "unknown"), &program));
        // A number fits both, and what was computed is as wide as it looks.
        let with = |other| either("int", "int").replace("(%b : i64)", other);
        assert!(gives(&with("(%eight : i64)"), &program));
        assert!(!gives(&with("(%rdi : i64)"), &program));
        // Somebody reads it.
        let read = Told {
            is_result_read: true,
            ..program
        };
        assert!(gives(&either("int", "wide"), &read));
    }

    #[test]
    fn a_result_somebody_may_read_stays() {
        let kept = (true, 1, vec![]);
        for program in [
            Told {
                functions: vec![(ENTRY, "main")],
                ..two()
            },
            Told {
                is_result_read: true,
                ..two()
            },
            Told {
                is_only_called: false,
                ..two()
            },
        ] {
            assert_eq!(found(&sometimes(""), &program, &x86()), kept);
        }
        let program = two();
        assert_eq!(found(&sometimes(&call("f")), &program, &x86()), kept);
        assert!(!found(&sometimes(&call("other")), &program, &x86()).0);
        // The first argument comes where a result goes.
        let same = Conventions {
            integers: vec![RAX],
            ..x86()
        };
        assert_eq!(found(&sometimes(""), &program, &same), kept);
    }

    #[test]
    fn a_result_that_is_no_number_in_one_register_stays() {
        let whole = Signature {
            returns: true,
            ..Signature::default()
        };
        let real = Signature {
            real_result: Some(8),
            ..whole.clone()
        };
        let pair = Signature {
            second: Second::Pair,
            ..whole
        };
        let context = Context {
            known: &two(),
            conventions: &x86(),
            entry: ENTRY,
        };
        for signature in [real, pair, Signature::default()] {
            let mut after = signature.clone();
            let mut function = x86_function(&sometimes(""));
            function
                .forget_leftover_result(&context, &mut after)
                .unwrap();
            assert_eq!(after, signature);
        }
    }

    #[test]
    fn a_function_whose_result_is_read_after_all_is_told() {
        let program = Told {
            gives_nothing: vec![OTHER],
            ..two()
        };
        let named = sometimes(&call("other"));
        assert_eq!(found(&named, &program, &x86()).2, [OTHER]);
        let by_address = named.replace("high.call", "pcode.call").replace(
            "callee = \"other\"",
            &format!("target = {OTHER} : ui64, inputs = []"),
        );
        assert_eq!(found(&by_address, &program, &x86()).2, [OTHER]);
        let unread = named.replace("(%rsi, %c)", "(%rsi, %rsi)");
        assert!(found(&unread, &program, &x86()).2.is_empty());
        assert!(found(&named, &two(), &x86()).2.is_empty());
    }
}
