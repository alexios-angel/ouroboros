//! The `_ouro` extension module: the compiled part of `ouro`, as Python sees
//! it.
//!
//! This crate only translates. What is computed is in a crate of its own that
//! knows nothing of Python (`ouro-sleigh` for the instruction decoder,
//! `ouro-ir` for the decompiler's passes, `ouro-analysis` for the value
//! sets), and this one turns Python's arguments into that crate's, and its
//! results and errors back into Python's.
//!
//! # When something cannot go on
//!
//! Nothing here guesses. What is compiled alone, as `simplify` is, raises an
//! `IrError` and leaves the function as it was. Bytes that are no instruction
//! are a `DecodeError`.
//!
//! The value sets are still a *twin* of some Python, and raise none. Where the Python would
//! do something a twin does not repeat, the twin stops, and the Python does
//! the work instead for that one function, with the same arguments. A panic inside a twin is caught and treated the same way,
//! and is counted, so that a test can require that there were none.
//!
//! What the Python raises when it is asked something is raised again as it is,
//! once the compiled side has stopped.

mod calls;
mod contexts;
mod decoder;
mod errors;
mod exprs;
mod held;
mod heritage;
mod host;
mod lift;
mod numbers;
mod objects;
mod simplify;
mod valuesets;

use pyo3::prelude::*;

#[pymodule(name = "_ouro")]
mod module {
    use ouro_core::Opcode;
    use ouro_ir::kinds::Kind;
    use pyo3::prelude::*;

    #[pymodule_export]
    use crate::contexts::ContextDatabase;
    #[pymodule_export]
    use crate::decoder::{Decoded, Decoder, Handle, Image, Operand};
    #[pymodule_export]
    use crate::errors::{DecodeError, IrError};
    #[pymodule_export]
    use crate::exprs::{Expr, Exprs};
    #[pymodule_export]
    use crate::held::Held;
    #[pymodule_export]
    use crate::heritage::heritage;
    #[pymodule_export]
    use crate::lift::lift;
    #[pymodule_export]
    use crate::numbers::evaluate;
    #[pymodule_export]
    use crate::simplify::{promote, settle, simplify, structure};
    #[pymodule_export]
    use crate::valuesets::{value_sets, value_sets_counts};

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
        module.add("OPERATIONS", operations.collect::<Vec<_>>())
    }
}
