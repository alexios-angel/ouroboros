//! Known numbers, and what computations make of them.

use num_bigint::{BigInt, BigUint, Sign};
use ouro_core::{Number, Opcode};
use pyo3::prelude::*;

/// A whole number of the Python's. That has no widest and may be below zero:
/// these are its lowest 512 bits.
pub struct Whole(pub Number);

impl FromPyObject<'_, '_> for Whole {
    type Error = PyErr;

    fn extract(given: Borrowed<'_, '_, PyAny>) -> PyResult<Self> {
        // Nearly every number is one of these, which needs no bytes made for it.
        if let Ok(word) = given.extract::<u64>() {
            return Ok(Self(Number::from(word)));
        }
        let whole: BigInt = given.extract()?;
        let above = if whole.sign() == Sign::Minus { 0xFF } else { 0 };
        let mut bytes = whole.to_signed_bytes_le();
        bytes.resize(Number::BYTES, above);
        Ok(Self(Number::from_le_slice(&bytes)))
    }
}

impl<'py> IntoPyObject<'py> for Whole {
    type Target = PyAny;
    type Output = Bound<'py, PyAny>;
    type Error = PyErr;

    fn into_pyobject(self, py: Python<'py>) -> PyResult<Self::Output> {
        if let Ok(word) = u64::try_from(self.0) {
            return Ok(word.into_pyobject(py)?.into_any());
        }
        let bytes = self.0.to_le_bytes::<{ Number::BYTES }>();
        Ok(BigUint::from_bytes_le(&bytes).into_pyobject(py)?.into_any())
    }
}

/// What the computation of p-code numbered `code` makes of known numbers.
///
/// `sizes` are the widths of the inputs in bytes and `size` that of the
/// result. Every number is cut to its width. None for what comes to no number, and for what isn't worked out
/// here, as a computation of floating-point numbers is not.
#[pyfunction]
#[expect(
    clippy::needless_pass_by_value,
    reason = "a Python list is read into a vector of its own"
)]
pub fn evaluate(code: u32, values: Vec<Whole>, sizes: Vec<u32>, size: u32) -> Option<Whole> {
    let opcode = Opcode::from_number(code)?;
    let values: Vec<Number> = values.into_iter().map(|value| value.0).collect();
    ouro_core::evaluate(opcode, &values, &sizes, size).map(Whole)
}
