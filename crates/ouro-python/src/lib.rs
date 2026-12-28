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
//! `IrError` and leaves the function as it was.
//!
//! What is still a *twin* of some Python never raises. Where the Python would
//! do something a twin does not repeat, the twin stops, and the Python does
//! the work instead: for that one instruction, or that one function, with the
//! same arguments. A panic inside a twin is caught and treated the same way,
//! and is counted, so that a test can require that there were none.

mod calls;
mod constants;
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
mod structure;
mod valuesets;

use pyo3::prelude::*;

#[pymodule(name = "_ouro")]
mod module {
    use ouro_core::Opcode;
    use ouro_ir::kinds::Kind;
    use pyo3::prelude::*;

    #[pymodule_export]
    use crate::constants::constants;
    #[pymodule_export]
    use crate::decoder::{Decoded, Decoder, Image};
    #[pymodule_export]
    use crate::errors::IrError;
    #[pymodule_export]
    use crate::exprs::{Expr, Exprs};
    #[pymodule_export]
    use crate::held::Held;
    #[pymodule_export]
    use crate::heritage::{heritage, heritage_counts};
    #[pymodule_export]
    use crate::lift::{lift, lift_counts};
    #[pymodule_export]
    use crate::numbers::evaluate;
    #[pymodule_export]
    use crate::simplify::simplify;
    #[pymodule_export]
    use crate::structure::{structure, structure_counts};
    #[pymodule_export]
    use crate::valuesets::{value_sets, value_sets_counts};

    /// Tell the Python which layout of a language image this build reads, the
    /// folds of `settle` it can say would find nothing, each with its bit, and
    /// the operations of p-code, each with its number.
    ///
    /// And the operations of every dialect, in the order of their tables: the
    /// name of each, what it reads and makes, what it carries (the name of
    /// each property, what it holds, and whether it may be left out) and what
    /// it does besides making its results.
    #[pymodule_init]
    fn init(module: &Bound<'_, PyModule>) -> PyResult<()> {
        module.add("IMAGE_FORMAT", ouro_sleigh::image::FORMAT)?;
        module.add("SETTLE_FOLDS", ouro_ir::FOLDS.to_vec())?;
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
