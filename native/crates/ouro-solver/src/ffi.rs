//! What Python calls.
//!
//! `src/ouroboros/solver/native.py` loads this library with `ctypes` and calls
//! the functions here, one call at a time. Arrays come as a pointer and a
//! length. Every answer is a number; those below zero mean "the Python must
//! work this out itself", and `native.py` has the same numbers under its own
//! names.
//!
//! This is the one module with `unsafe` code. It is all of one kind: a
//! pointer and a length that Python vouches for are made into a slice
//! ([`view`]), and the functions are given names a C caller can find.

use std::panic::{AssertUnwindSafe, catch_unwind};
use std::sync::{Mutex, MutexGuard};

use crate::Refused;
use crate::cheap::Cheaply;
use crate::sat::Found;
use crate::solver::Solver;
use crate::store::Incoming;

/// The layout of what goes over, which `LAYOUT` in `native.py` must equal.
const LAYOUT: u32 = 2;

/// A search found that nothing makes the conditions hold.
const NO: i32 = 0;
/// A search found values that do.
const YES: i32 = 1;
/// A search ran out of budget.
const SPENT: i32 = 2;
/// The cheap layers found nothing. The guesses that fit are 1 to 4.
const NOTHING: i32 = 0;
/// The cheap layers found that single bits rule the question out.
const BITS: i32 = 5;
/// The question is one the Python must answer itself.
const REFUSED: i32 = -1;
/// Something went wrong in here and what was kept is gone. The Python must
/// hand its nodes over again.
const LOST: i32 = -2;

/// What is kept between calls. There is none until the first call, and none
/// after it is emptied or lost.
static KEPT: Mutex<Option<Box<Solver>>> = Mutex::new(None);

/// What is kept, whatever became of the call that last held it.
fn kept() -> MutexGuard<'static, Option<Box<Solver>>> {
    KEPT.lock()
        .unwrap_or_else(std::sync::PoisonError::into_inner)
}

/// Run `work` on what is kept. A refusal sends the question to the Python. A
/// panic must not cross into Python, so it empties what is kept and says so.
fn enter(work: impl FnOnce(&mut Solver) -> Result<i32, Refused>) -> i32 {
    let mut kept = kept();
    let solver = kept.get_or_insert_default();
    match catch_unwind(AssertUnwindSafe(|| work(solver))) {
        Ok(Ok(answer)) => answer,
        Ok(Err(Refused)) => REFUSED,
        Err(_) => {
            *kept = None;
            LOST
        }
    }
}

/// The `length` items at `start`, or none: an empty Python buffer may have no
/// address.
///
/// # Safety
///
/// Unless `length` is zero or `start` is null, `start` must point to `length`
/// items that stay as they are for as long as the slice is used.
unsafe fn view<'a, T>(start: *const T, length: usize) -> &'a [T] {
    if length == 0 || start.is_null() {
        &[]
    } else {
        // SAFETY: the caller vouches for `length` items at `start`.
        unsafe { std::slice::from_raw_parts(start, length) }
    }
}

/// Take in `count` nodes that are to lie from `base` on. Gives 0 when they
/// are kept.
///
/// # Safety
///
/// Every pointer must be valid for the length given with it: `count` entries
/// for `ops`, `widths` and `values`, three times that for `args`, and
/// `consts_len` bytes for `consts`.
#[unsafe(no_mangle)]
pub unsafe extern "C" fn ouro_solver_extend(
    base: usize,
    count: usize,
    ops: *const u8,
    widths: *const u32,
    args: *const i32,
    values: *const i64,
    consts: *const u8,
    consts_len: usize,
) -> i32 {
    // SAFETY: the caller vouches for each pointer and its length.
    let new = unsafe {
        Incoming {
            ops: view(ops, count),
            widths: view(widths, count),
            args: view(args, 3 * count),
            values: view(values, count),
            consts: view(consts, consts_len),
        }
    };
    enter(|solver| solver.extend(base, &new).map(|()| 0))
}

/// Drop every node that is kept.
#[unsafe(no_mangle)]
pub extern "C" fn ouro_solver_empty() -> i32 {
    *kept() = None;
    0
}

/// The cheap layers for the conditions at `roots`, whose unknowns are at
/// `named`: 1 to 4 for the guess that fits, 5 when single bits rule the
/// question out, 0 when neither, and -1 when the Python must work it out.
///
/// # Safety
///
/// `roots` must be valid for `roots_count` entries and `named` for
/// `named_count`.
#[unsafe(no_mangle)]
pub unsafe extern "C" fn ouro_solver_cheap(
    roots: *const u32,
    roots_count: usize,
    named: *const u32,
    named_count: usize,
) -> i32 {
    // SAFETY: the caller vouches for each pointer and its length.
    let (roots, named) = unsafe { (view(roots, roots_count), view(named, named_count)) };
    enter(|solver| {
        solver.ask(roots, named)?;
        Ok(match solver.cheap()? {
            Cheaply::Nothing => NOTHING,
            Cheaply::Guess(number) => i32::from(number),
            Cheaply::RuledOut => BITS,
        })
    })
}

/// Whether the conditions hold with the values at `told`: 1 or 0, or -1 when
/// the Python must work it out.
///
/// # Safety
///
/// As [`ouro_solver_cheap`], and `told` must be valid for `told_len` bytes.
#[unsafe(no_mangle)]
pub unsafe extern "C" fn ouro_solver_fits(
    roots: *const u32,
    roots_count: usize,
    named: *const u32,
    named_count: usize,
    told: *const u8,
    told_len: usize,
) -> i32 {
    // SAFETY: the caller vouches for each pointer and its length.
    let (roots, named, told) = unsafe {
        (
            view(roots, roots_count),
            view(named, named_count),
            view(told, told_len),
        )
    };
    enter(|solver| {
        solver.ask(roots, named)?;
        solver.fits(told).map(i32::from)
    })
}

/// Blast and search the conditions, looking at `budget` clauses at most.
/// Gives 0 for no, 1 for yes (with the named unknowns' values in `model`), 2
/// when the budget ran out, and -1 when the Python must answer. `steps` gets
/// the count of clauses looked at.
///
/// # Safety
///
/// As [`ouro_solver_cheap`]; `model` must be valid for `model_len` bytes that
/// nothing else reads or writes meanwhile, and `steps` for one number.
#[unsafe(no_mangle)]
pub unsafe extern "C" fn ouro_solver_search(
    roots: *const u32,
    roots_count: usize,
    named: *const u32,
    named_count: usize,
    budget: u64,
    model: *mut u8,
    model_len: usize,
    steps: *mut u64,
) -> i32 {
    // SAFETY: the caller vouches for each pointer and its length.
    let (roots, named) = unsafe { (view(roots, roots_count), view(named, named_count)) };
    let model: &mut [u8] = if model_len == 0 || model.is_null() {
        &mut []
    } else {
        // SAFETY: the caller vouches for `model_len` bytes at `model` that are its alone.
        unsafe { std::slice::from_raw_parts_mut(model, model_len) }
    };
    let mut taken = 0;
    let answer = enter(|solver| {
        solver.ask(roots, named)?;
        let found = solver.search(budget, model);
        taken = solver.steps();
        Ok(match found? {
            Found::Nothing => NO,
            Found::Model => YES,
            Found::Spent => SPENT,
        })
    });
    // SAFETY: the caller vouches for one number at `steps`.
    unsafe { *steps = taken };
    answer
}

/// The layout this library was built for. The Python checks it before use.
#[unsafe(no_mangle)]
pub extern "C" fn ouro_solver_version() -> u32 {
    LAYOUT
}

#[cfg(test)]
mod tests {
    use std::ptr;

    use super::{
        LAYOUT, NOTHING, REFUSED, YES, ouro_solver_cheap, ouro_solver_empty, ouro_solver_extend,
        ouro_solver_fits, ouro_solver_search, ouro_solver_version,
    };
    use crate::ops::Op;
    use crate::testing::Nodes;

    /// The one test that uses what is kept for Python: tests run side by
    /// side, and two would get in each other's way.
    #[test]
    fn a_question_crosses_the_c_interface_whole() {
        let mut nodes = Nodes::default();
        let x = nodes.var(8);
        let square = nodes.op(Op::Mul, 8, &[x, x]);
        let nine = nodes.constant(8, 9);
        let (roots, named) = ([nodes.eq(square, nine)], [x]);
        let new = nodes.incoming();
        let count = new.ops.len();
        let extend = || {
            // SAFETY: each pointer is to a slice of the length given with it.
            unsafe {
                ouro_solver_extend(
                    0,
                    count,
                    new.ops.as_ptr(),
                    new.widths.as_ptr(),
                    new.args.as_ptr(),
                    new.values.as_ptr(),
                    new.consts.as_ptr(),
                    new.consts.len(),
                )
            }
        };
        let (mut model, mut steps) = ([0xff_u8], 0_u64);

        assert_eq!(ouro_solver_version(), LAYOUT);
        assert_eq!(ouro_solver_empty(), 0);
        assert_eq!(extend(), 0);
        assert_eq!(extend(), REFUSED, "nodes for place 0 were taken twice");
        // SAFETY: each pointer is to an array of the length given with it, or is null with no length.
        unsafe {
            assert_eq!(
                ouro_solver_cheap(roots.as_ptr(), 1, named.as_ptr(), 1),
                NOTHING
            );
            let found = ouro_solver_search(
                roots.as_ptr(),
                1,
                named.as_ptr(),
                1,
                u64::MAX,
                model.as_mut_ptr(),
                1,
                &raw mut steps,
            );
            assert_eq!(found, YES);
            assert_eq!(model[0].wrapping_mul(model[0]), 9, "x is {:#x}", model[0]);
            assert!(steps > 0);
            assert_eq!(
                ouro_solver_fits(roots.as_ptr(), 1, named.as_ptr(), 1, model.as_ptr(), 1),
                1
            );
            // No names and no values, each with no address: the unknown is then one nobody named.
            assert_eq!(
                ouro_solver_fits(roots.as_ptr(), 1, ptr::null(), 0, ptr::null(), 0),
                REFUSED
            );
            steps = 7;
            assert_eq!(
                ouro_solver_search(
                    roots.as_ptr(),
                    1,
                    ptr::null(),
                    0,
                    u64::MAX,
                    ptr::null_mut(),
                    0,
                    &raw mut steps
                ),
                REFUSED
            );
            assert_eq!(steps, 0, "a question that is refused takes no steps");
            assert_eq!(ouro_solver_empty(), 0);
            assert_eq!(
                ouro_solver_cheap(roots.as_ptr(), 1, named.as_ptr(), 1),
                REFUSED,
                "nothing is kept"
            );
        }
    }
}
