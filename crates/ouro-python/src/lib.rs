//! The `_ouro` extension module: the compiled part of `ouro`, as Python sees
//! it.
//!
//! This crate only translates. What is computed is in a crate of its own that
//! knows nothing of Python (`ouro-sleigh` for the instruction decoder,
//! `ouro-ir` for the decompiler's passes, `ouro-analysis` for the value
//! sets, `ouro-engine` for a whole program at once), and this one turns Python's arguments into that crate's, and its
//! results and errors back into Python's.
//!
//! # When something cannot go on
//!
//! Nothing here guesses. What cannot go on raises an `IrError`, and leaves the
//! function as it was. So does a panic, which is a fault of the compiled side.
//! Bytes that are no instruction are a `DecodeError`.
//!
//! What the Python raises when it is asked something is raised again as it is,
//! once the compiled side has stopped.

mod attributes;
mod calls;
mod contexts;
mod decoder;
mod errors;
mod exprs;
mod function;
mod heritage;
mod host;
mod lift;
mod numbers;
mod objects;
mod pointers;
mod simplify;
mod valuesets;
mod whole;

use mimalloc::MiMalloc;
use pyo3::prelude::*;

/// Gives out the memory of the compiled part. What Python itself needs comes
/// from elsewhere.
#[global_allocator]
static MEMORY: MiMalloc = MiMalloc;

#[pymodule(name = "_ouro")]
mod module {
    use ouro_core::Opcode;
    use ouro_ir::kinds::Kind;
    use pyo3::prelude::*;

    #[pymodule_export]
    use crate::attributes::Bytes;
    #[pymodule_export]
    use crate::contexts::ContextDatabase;
    #[pymodule_export]
    use crate::decoder::{Decoded, Decoder, Handle, Image, Operand};
    #[pymodule_export]
    use crate::errors::{DecodeError, IrError, RemovedError};
    #[pymodule_export]
    use crate::exprs::{Expr, Exprs};
    #[pymodule_export]
    use crate::function::Function;
    #[pymodule_export]
    use crate::heritage::heritage;
    #[pymodule_export]
    use crate::lift::lift;
    #[pymodule_export]
    use crate::numbers::evaluate;
    #[pymodule_export]
    use crate::pointers::Pointers;
    #[pymodule_export]
    use crate::simplify::{promote, settle, simplify, structure};
    #[pymodule_export]
    use crate::valuesets::value_sets;
    #[pymodule_export]
    use crate::whole::write_source;

    /// What a class of `ouroboros.ir` is made from: an operation's name in
    /// the text form and in its enum, what it reads, makes and carries, how
    /// wide its result is, and what is said of it.
    type Class = (
        String,
        &'static str,
        &'static [&'static str],
        &'static [&'static str],
        Vec<(&'static str, &'static str, bool)>,
        &'static str,
        &'static str,
    );

    /// One for each computation, and then one for each entry of a table.
    fn classes() -> Vec<Class> {
        let computations = Opcode::ALL.iter().filter(|opcode| opcode.is_computation());
        let computations = computations.map(|opcode| {
            let name = Kind::from(*opcode).called().into_owned();
            let result: &[_] = &["result"];
            let (variant, about) = (opcode.variant(), opcode.about());
            let (reads, width) = (opcode.inputs(), opcode.width());
            (name, variant, reads, result, Vec::new(), width, about)
        });
        let described = Kind::described().map(|held| {
            let carried = held.properties.iter();
            let carried = carried.map(|one| (one.name, one.holds, one.optional));
            let (name, carried) = (held.name.to_owned(), carried.collect());
            (
                name,
                held.variant,
                held.operands,
                held.results,
                carried,
                if held.name == "pcode.bool" { "bit" } else { "" },
                held.about,
            )
        });
        computations.chain(described).collect()
    }

    /// Tell the Python the operations of p-code, each with its number.
    ///
    /// And the operations of every dialect, in the order of their tables: the
    /// name of each, what it reads and makes, what it carries (the name of
    /// each property, what it holds, and whether it may be left out) and what
    /// it does besides making its results.
    #[pymodule_init]
    fn init(module: &Bound<'_, PyModule>) -> PyResult<()> {
        let opcodes = Opcode::ALL.iter();
        let opcodes = opcodes.map(|opcode| (opcode.name(), opcode.number()));
        module.add("OPCODES", opcodes.collect::<Vec<_>>())?;
        let operations = Kind::described().map(|held| {
            let carried = held.properties.iter();
            let carried = carried.map(|one| (one.name, one.holds, one.optional));
            (
                held.name,
                held.operands.to_vec(),
                held.results.to_vec(),
                carried.collect::<Vec<_>>(),
                held.does.name(),
            )
        });
        module.add("OPERATIONS", operations.collect::<Vec<_>>())?;
        module.add("CLASSES", classes())
    }
}
