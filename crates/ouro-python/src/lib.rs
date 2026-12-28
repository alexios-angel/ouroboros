//! The `_ouro` extension module: `ouro`'s compiled twins, as Python sees them.
//!
//! This crate only translates. What a twin computes is in a crate of its own
//! that knows nothing of Python (`ouro-sleigh` for the instruction decoder,
//! `ouro-ir` for the decompiler's passes, `ouro-analysis` for the value
//! sets), and this one turns Python's arguments into that crate's, and its
//! results and errors back into Python's.
//!
//! # When a twin stops short
//!
//! A twin never guesses. Where the Python would do something a twin does not
//! repeat, the twin stops, and the Python does the work instead: for that one
//! instruction, or that one function, with the same arguments. A panic inside
//! a twin is caught and treated the same way, and is counted, so that a test
//! can require that there were none.

mod calls;
mod constants;
mod decoder;
mod held;
mod heritage;
mod host;
mod lift;
mod objects;
mod simplify;
mod structure;
mod valuesets;

// Python calls the solver through the C interface of its crate, with ctypes. Naming the
// crate links it into this module, whose file ctypes then opens.
use ouro_solver as _;
use pyo3::prelude::*;

#[pymodule(name = "_ouro")]
mod module {
    use pyo3::prelude::*;

    #[pymodule_export]
    use crate::constants::constants;
    #[pymodule_export]
    use crate::decoder::{Decoded, Decoder, Image};
    #[pymodule_export]
    use crate::held::{Held, held_counts};
    #[pymodule_export]
    use crate::heritage::{heritage, heritage_counts};
    #[pymodule_export]
    use crate::lift::{lift, lift_counts};
    #[pymodule_export]
    use crate::simplify::{simplify, simplify_counts, simplify_knows};
    #[pymodule_export]
    use crate::structure::{structure, structure_counts};
    #[pymodule_export]
    use crate::valuesets::{value_sets, value_sets_counts, value_sets_evaluate};

    /// Tell the Python which layout of a language image this build reads, the
    /// p-code numbers `simplify` knows by name and those of every operation,
    /// the folds of `settle` it can say would find nothing, each with its bit,
    /// and the classes the twins know by name: each with its kind and what
    /// the twins take for granted of it (how many successors it hands values
    /// to, whether it ends a block, whether it is dead once nothing reads it).
    /// And the classes only a twin makes, each with its kind.
    #[pymodule_init]
    fn init(module: &Bound<'_, PyModule>) -> PyResult<()> {
        module.add("IMAGE_FORMAT", ouro_sleigh::image::FORMAT)?;
        module.add("OPCODE_NAMES", ouro_ir::kinds::OPCODE_NAMES.to_vec())?;
        module.add("SETTLE_FOLDS", ouro_ir::FOLDS.to_vec())?;
        let opcodes = ouro_core::Opcode::ALL.iter();
        let opcodes = opcodes.map(|opcode| (opcode.name(), opcode.number()));
        module.add("OPCODES", opcodes.collect::<Vec<_>>())?;
        let classes: Vec<_> = ouro_ir::kinds::CLASS_NAMES
            .iter()
            .filter_map(|(name, kind)| {
                let facts = ouro_ir::kinds::Facts::named(*kind)?;
                Some((*name, *kind, facts.hands, facts.ends, facts.dead_unread))
            })
            .collect();
        module.add("CLASSES", classes)?;
        module.add("MADE", ouro_ir::kinds::MADE_NAMES.to_vec())
    }
}
