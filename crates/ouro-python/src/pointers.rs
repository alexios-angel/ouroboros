//! The addresses a program's data may hold, for `ouroboros.db.program`. What
//! finds them is `ouro_analysis::Pointers`.

use pyo3::prelude::*;
use pyo3::pybacked::PyBackedBytes;

/// The addresses that some data may hold.
#[pyclass(module = "_ouro", frozen)]
pub struct Pointers(ouro_analysis::Pointers);

#[pymethods]
impl Pointers {
    /// Those in any of `data` that lie from `start` up to `stop`.
    #[new]
    #[expect(
        clippy::needless_pass_by_value,
        reason = "a Python list is read into a vector of its own"
    )]
    fn new(py: Python<'_>, data: Vec<PyBackedBytes>, start: u64, stop: u64) -> Self {
        py.detach(|| {
            let data = data.iter().map(|bytes| &**bytes);
            Self(ouro_analysis::Pointers::found(data, &(start..stop)))
        })
    }

    /// Whether the data may hold this address.
    fn hold(&self, address: u64) -> bool {
        self.0.hold(address)
    }
}
