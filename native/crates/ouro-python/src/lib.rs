//! The `_ouro` extension module: `ouro`'s compiled twins, as Python sees them.
//!
//! This crate only translates. What a twin computes is in a crate of its own
//! that knows nothing of Python (`ouro-sleigh` for the instruction decoder),
//! and this one turns Python's arguments into that crate's, and its results
//! and errors back into Python's.
//!
//! `ouroboros.core.native` loads the module, and only while the Python
//! sources it repeats are unchanged since it was built.
//!
//! # When a twin stops short
//!
//! A twin never guesses. Where the Python would do something a twin does not
//! repeat, the twin stops, and this crate asks the Python instead: for that
//! one instruction, with the same arguments. A panic inside a twin is caught
//! and treated the same way, and is counted, so that a test can require that
//! there were none.

mod decoder;
mod objects;

use pyo3::prelude::*;

#[pymodule(name = "_ouro")]
mod module {
    use pyo3::prelude::*;

    #[pymodule_export]
    use crate::decoder::{Decoded, Decoder, Image};

    /// Tell the Python which layout of a language image this build reads.
    #[pymodule_init]
    fn init(module: &Bound<'_, PyModule>) -> PyResult<()> {
        module.add("IMAGE_FORMAT", ouro_sleigh::image::FORMAT)
    }
}
