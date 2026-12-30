//! What an operation carries, as Python has it.
//!
//! A number is an `int`, a text a `str`, a list a `tuple`, and what is only
//! there or not is `True`. A run of bytes is a [`Bytes`].

use ouro_ir::{Attr, Attributes, Number};
use pyo3::exceptions::{PyTypeError, PyValueError};
use pyo3::prelude::*;
use pyo3::types::{PyBool, PyInt, PyString, PyTuple};

use crate::numbers::Whole;

/// A run of bytes: some of a register, of a temporary or of the stack frame.
#[pyclass(
    module = "_ouro",
    name = "Place",
    frozen,
    eq,
    hash,
    get_all,
    from_py_object
)]
#[derive(Clone, Copy, PartialEq, Eq, Hash)]
pub struct Bytes {
    /// The number of its address space, or `None` for the stack frame.
    space: Option<u32>,
    /// Where it starts. In the stack frame, counted from where the stack
    /// pointer was when the function was entered.
    offset: i128,
    /// How many bytes it is.
    size: u32,
}

#[pymethods]
impl Bytes {
    #[new]
    fn new(space: Option<u32>, offset: i128, size: u32) -> PyResult<Self> {
        let made = Self {
            space,
            offset,
            size,
        };
        made.place().map(|_| made)
    }

    fn __repr__(&self) -> String {
        let space = self.space.map_or("None".into(), |space| space.to_string());
        format!("Place({space}, {:#x}, {})", self.offset, self.size)
    }
}

impl Bytes {
    fn place(&self) -> PyResult<ouro_ir::Place> {
        let far = || PyValueError::new_err("a place that starts at no offset there is");
        Ok(match self.space {
            None => ouro_ir::Place::stack(self.offset.try_into().map_err(|_| far())?, self.size),
            Some(space) => ouro_ir::Place {
                space,
                offset: self.offset.try_into().map_err(|_| far())?,
                size: self.size,
            },
        })
    }
}

impl From<ouro_ir::Place> for Bytes {
    fn from(place: ouro_ir::Place) -> Self {
        let (space, offset) = match place.stack_offset() {
            Some(offset) => (None, offset.into()),
            None => (Some(place.space), place.offset.into()),
        };
        Self {
            space,
            offset,
            size: place.size,
        }
    }
}

fn whole(py: Python<'_>, number: impl Into<i128>) -> PyResult<Bound<'_, PyAny>> {
    Ok(number.into().into_pyobject(py)?.into_any())
}

/// One thing an operation carries, for Python.
pub fn shown<'py>(py: Python<'py>, attr: &Attr) -> PyResult<Bound<'py, PyAny>> {
    let all = |items: Vec<PyResult<Bound<'py, PyAny>>>| {
        let items: Vec<_> = items.into_iter().collect::<PyResult<_>>()?;
        Ok(PyTuple::new(py, items)?.into_any())
    };
    match attr {
        Attr::Unit => Ok(PyBool::new(py, true).to_owned().into_any()),
        Attr::Number { value, .. } => Whole(*value).into_pyobject(py),
        Attr::Int(held) => whole(py, *held),
        Attr::Address(held) => whole(py, *held),
        Attr::Text(held) | Attr::Other(held) => Ok(PyString::new(py, held).into_any()),
        Attr::Place(held) => Ok(Bytes::from(*held).into_pyobject(py)?.into_any()),
        Attr::List(held) => all(held.iter().map(|one| shown(py, one)).collect()),
        Attr::Counts(held) => all(held.iter().map(|one| whole(py, *one)).collect()),
        Attr::Ints(held) => all(held.iter().map(|one| whole(py, *one)).collect()),
    }
}

/// One thing an operation is to carry, from Python. `False` and `None` say
/// nothing, and are left out.
fn read(given: &Bound<'_, PyAny>) -> PyResult<Option<Attr>> {
    if given.is_none() {
        return Ok(None);
    }
    if let Ok(flag) = given.cast::<PyBool>() {
        return Ok(flag.is_true().then_some(Attr::Unit));
    }
    if given.is_instance_of::<PyInt>() {
        return number(given).map(Some);
    }
    if let Ok(text) = given.cast::<PyString>() {
        return Ok(Some(Attr::Text(text.to_str()?.into())));
    }
    if let Ok(place) = given.extract::<Bytes>() {
        return place.place().map(|place| Some(Attr::Place(place)));
    }
    if let Ok(several) = given.try_iter() {
        let one = |item: PyResult<Bound<'_, PyAny>>| {
            read(&item?)?
                .ok_or_else(|| PyTypeError::new_err("a list with nothing in it at a place"))
        };
        return several
            .map(one)
            .collect::<PyResult<_>>()
            .map(|all| Some(Attr::List(all)));
    }
    let kind = given.get_type();
    Err(PyTypeError::new_err(format!(
        "an operation can't carry a {}",
        kind.name()?
    )))
}

/// A number that fits into 64 bits with a sign is a plain one, one that fits
/// without is an address, and any other is as long as it is. The operation
/// it is for reads whichever it carries.
fn number(given: &Bound<'_, PyAny>) -> PyResult<Attr> {
    if let Ok(held) = given.extract::<i64>() {
        return Ok(Attr::Int(held));
    }
    if let Ok(held) = given.extract::<u64>() {
        return Ok(Attr::Address(held));
    }
    let Whole(value) = given.extract()?;
    let back = Whole(value).into_pyobject(given.py())?;
    if value == Number::ZERO || !back.eq(given)? {
        return Err(PyValueError::new_err(
            "a number of more than 512 bits, or far below zero",
        ));
    }
    Ok(Attr::Number { value, bits: None })
}

/// All an operation is to carry.
pub fn all_of(given: Vec<(String, Bound<'_, PyAny>)>) -> PyResult<Attributes> {
    let mut found = Attributes::new();
    for (name, held) in given {
        if let Some(attr) = read(&held)? {
            found.push((name.into(), attr));
        }
    }
    Ok(found)
}
