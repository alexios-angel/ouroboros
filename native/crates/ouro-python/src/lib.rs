//! The `_ouro` extension module: `ouro`'s compiled twins, as Python sees them.
//!
//! This crate only translates. What a twin computes is in a crate of its own
//! that knows nothing of Python (`ouro-sleigh` for the instruction decoder,
//! `ouro-ir` for the decompiler's `simplify`), and this one turns Python's
//! arguments into that crate's, and its results and errors back into Python's.
//!
//! `ouroboros.core.native` loads the module, and only while the Python
//! sources it repeats are unchanged since it was built.
//!
//! # When a twin stops short
//!
//! A twin never guesses. Where the Python would do something a twin does not
//! repeat, the twin stops, and the Python does the work instead: for that one
//! instruction, or that one function, with the same arguments. A panic inside
//! a twin is caught and treated the same way, and is counted, so that a test
//! can require that there were none.

mod decoder;
mod objects;
mod simplify;

use pyo3::prelude::*;

#[pymodule(name = "_ouro")]
mod module {
    use pyo3::prelude::*;

    #[pymodule_export]
    use crate::decoder::{Decoded, Decoder, Image};
    #[pymodule_export]
    use crate::simplify::{simplify, simplify_counts, simplify_knows};

    /// Tell the Python which layout of a language image this build reads, and
    /// the p-code numbers `simplify` knows by name.
    #[pymodule_init]
    fn init(module: &Bound<'_, PyModule>) -> PyResult<()> {
        module.add("IMAGE_FORMAT", ouro_sleigh::image::FORMAT)?;
        module.add("OPCODE_NAMES", ouro_ir::kinds::OPCODE_NAMES.to_vec())
    }
}
