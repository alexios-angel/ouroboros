//! A whole program at once: `ouro-engine`, as Python sees it.

use std::fmt::Display;
use std::path::PathBuf;

use ouro_engine::{Limits, Target, Whole, end_above, size};
use ouro_program::Program;
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;

/// What a run may use: threads, where 0 is as many as the processor has, and
/// how much memory and storage, each such as `8G`.
type May = (usize, Option<String>, Option<String>);

/// Decompile a program into a folder of source files and headers. `image` and
/// `told` say what its processor is. Gives back how it went, in words.
///
/// If it takes more memory than it may, the process ends with an error:
/// nobody can stop the threads in the middle of a function.
#[pyfunction]
#[expect(clippy::needless_pass_by_value, reason = "Python gives them")]
pub fn write_source(
    py: Python<'_>,
    program: Vec<u8>,
    processor: (Vec<u8>, String),
    folder: PathBuf,
    may: May,
) -> PyResult<String> {
    let (threads, memory, storage) = may;
    let bytes = |text: Option<String>| text.map(|text| size(&text)).transpose();
    let limits = Limits {
        memory: bytes(memory).map_err(wrong)?,
        storage: bytes(storage).map_err(wrong)?,
    };
    let target = Target::read(&processor.0, processor.1.as_bytes()).map_err(wrong)?;
    if let Some(most) = limits.memory {
        end_above(most, Some(folder.clone()));
    }
    py.detach(|| {
        let program = Program::read(&program).map_err(wrong)?;
        let whole = Whole {
            program: &program,
            target: &target,
            only: &[],
            threads,
            limits,
        };
        let (report, written) = whole.write_project(&folder, &|_| ())?;
        Ok(format!("{report}; {written}"))
    })
}

fn wrong(error: impl Display) -> PyErr {
    PyValueError::new_err(error.to_string())
}
