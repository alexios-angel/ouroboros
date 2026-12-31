//! Forgets what a register held above the byte or the half that is set and
//! read.
//!
//! An instruction that sets only the low byte of a register keeps the rest of
//! it. So a value in a loop is made of its own upper part from the turn
//! before, and the first turn's of what the caller left there, which makes a
//! parameter of a register nobody passed anything in. Where nothing reads
//! that upper part but to carry it on, the value is the byte alone.
//!
//! Nor is a register a parameter that is only pushed to move the stack
//! pointer. That is known once the frame is recovered, which is after the
//! parameters were first counted.

use ouro_core::Opcode::{IntZExt, Piece};

use crate::Stop;
use crate::function::{Function, ValueId};
use crate::heritage::simplify_once;
use crate::inputs::sides;
use crate::kinds::{Kind, Pcode};
use crate::lanes::demands;
use crate::make::compute;
use crate::place::Place;
use crate::prototype::{Signature, parameters_up_to};

impl Function {
    /// The lower of the two parts `whole` is put together of, where that is all
    /// that is read of it: its `read` low bytes.
    fn read_part(&self, whole: ValueId, read: u32) -> Result<Option<ValueId>, Stop> {
        let Some((_, low)) = sides(self, whole, Piece)? else {
            return Ok(None);
        };
        let is_enough = self.is_read(whole) && read <= self.size_of(low)?;
        Ok(is_enough.then_some(low))
    }
}

/// Make a value put together of two parts its lower one alone, where no more
/// of it is read. Says whether there was one.
fn forget_upper(function: &mut Function) -> Result<bool, Stop> {
    let joined = function.every_op();
    let joined: Vec<_> = joined.filter(|op| function[*op].kind == Piece).collect();
    if joined.is_empty() {
        return Ok(false);
    }
    let need = demands(function)?;
    let mut changed = false;
    for op in joined {
        let whole = function.result(op);
        if let Some(low) = function.read_part(whole, need[whole.index()])? {
            let size = function.size_of(whole)?;
            let wide = compute(function, IntZExt, &[low], size.into())?;
            function.replace_op(op, wide)?;
            changed = true;
        }
    }
    Ok(changed)
}

/// How many of `registers`, in their order, there are up to the last one the
/// function reads as its caller left it.
fn registers_read(function: &Function, registers: &[Place]) -> usize {
    let read = function.every_op().filter_map(|op| {
        let Kind::Pcode(Pcode::Input { varnode }) = function[op].kind else {
            return None;
        };
        let read = function.is_read(function.result(op));
        read.then(|| parameters_up_to(registers, varnode))
    });
    read.max().unwrap_or(0)
}

impl Function {
    /// Forget the parts of registers that nothing reads, and count no register
    /// among the parameters of `signature` that only such a part was read of.
    ///
    /// # Errors
    ///
    /// A [`Stop`], when a step cannot go on. The function is then of no more
    /// use.
    pub fn forget_unread(&mut self, signature: &mut Signature) -> Result<(), Stop> {
        if forget_upper(self)? {
            simplify_once(self)?;
        }
        let read = registers_read(self, &signature.registers) as u32;
        // A floating-point number nothing reads keeps its place.
        let reals = signature.reals.iter().map(|(index, _)| index + 1).max();
        signature.params = signature.params.min(read.max(reals.unwrap_or(0)));
        Ok(())
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::testing::{RDI, RSI, back, printed, x86_function};

    /// A function that adds to a number put together of `rsi` and `rdi`, and
    /// keeps the lower half of the sum.
    fn half_kept() -> String {
        "%w = \"pcode.piece\"(%rsi, %rdi) : (i64, i64) -> i128\n\
         %m = \"pcode.int_add\"(%w, %xmm0) : (i128, i128) -> i128\n\
         %x = \"pcode.subpiece\"(%m, %zero) : (i128, i32) -> i64\n\
         \"pcode.store\"(%rdx, %x) : (i64, i64) -> ()\n"
            .to_owned()
            + &back(&["rax"])
    }

    /// The same that keeps all of the sum.
    fn all_kept() -> String {
        half_kept().replace("(%rdx, %x) : (i64, i64)", "(%rdx, %m) : (i64, i128)")
    }

    #[test]
    fn a_number_is_its_lower_part_where_no_more_of_it_is_read() {
        let mut function = x86_function(&half_kept());
        assert_eq!(forget_upper(&mut function), Ok(true));
        let (joined, low) = (
            "piece\"(%rsi, %rdi) : (i64, i64)",
            "int_zext\"(%rdi) : (i64)",
        );
        let expected = x86_function(&half_kept().replace(joined, low));
        assert_eq!(printed(&function), printed(&expected));
        // One that nothing reads at all is left for others to clean up.
        let unread = half_kept().replace("(%w, %xmm0)", "(%xmm0, %xmm0)");
        for body in [all_kept(), unread] {
            let mut function = x86_function(&body);
            assert_eq!(forget_upper(&mut function), Ok(false));
            assert_eq!(printed(&function), printed(&x86_function(&body)));
        }
    }

    #[test]
    fn a_register_counts_as_a_parameter_where_something_reads_it() {
        let params = |body: &str, params, reals: &[(u32, u32)]| {
            let mut signature = Signature {
                params,
                reals: reals.to_vec(),
                registers: vec![RDI, RSI],
                ..Signature::default()
            };
            let mut function = x86_function(body);
            function.forget_unread(&mut signature).unwrap();
            signature.params
        };
        assert_eq!(params(&half_kept(), 2, &[]), 1);
        assert_eq!(params(&all_kept(), 2, &[]), 2);
        assert_eq!(params(&back(&["rdi"]), 2, &[]), 1);
        // A floating-point number nothing reads keeps its place.
        assert_eq!(params(&half_kept(), 2, &[(1, 8)]), 2);
        // What is read here is not counted anew.
        assert_eq!(params(&all_kept(), 0, &[]), 0);
    }
}
