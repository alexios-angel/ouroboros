//! The instruction decoder: `Image`, `Decoder` and `Decoded`. What they compute
//! is `ouro_sleigh::decoder`.

use std::cell::Cell;
use std::panic::{AssertUnwindSafe, catch_unwind};
use std::sync::Arc;

use ouro_sleigh::context::Context;
use ouro_sleigh::decoder::{self, Instruction, Printed, Shown, Stop};
use ouro_sleigh::image;
use ouro_sleigh::pcode::PcodeOp;
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;
use pyo3::types::{PyBytes, PyInt, PyList};

use crate::errors::DecodeError;
use crate::objects::Objects;

thread_local! {
    /// Room for the operations of one instruction, kept from the instruction
    /// lifted before on this thread so that lifting asks the allocator for nothing.
    static SPARE_OPS: Cell<Vec<PcodeOp>> = const { Cell::new(Vec::new()) };
}

/// A processor language, laid out by `ouroboros.sleigh.image`.
#[pyclass(frozen, module = "_ouro")]
pub struct Image {
    pub(crate) inner: Arc<image::Image>,
}

#[pymethods]
impl Image {
    #[new]
    fn new(data: &[u8]) -> PyResult<Self> {
        let inner =
            image::Image::parse(data).map_err(|error| PyValueError::new_err(error.to_string()))?;
        Ok(Self {
            inner: Arc::new(inner),
        })
    }
}

/// Decodes the instructions of one language.
#[pyclass(frozen, module = "_ouro")]
pub struct Decoder {
    image: Arc<image::Image>,
    objects: Objects,
}

#[pymethods]
impl Decoder {
    #[new]
    fn new(
        py: Python<'_>,
        image: &Bound<'_, Image>,
        varnode_class: Py<PyAny>,
        op_class: Py<PyAny>,
    ) -> PyResult<Self> {
        Ok(Self {
            image: Arc::clone(&image.get().inner),
            objects: Objects::new(py, varnode_class, op_class)?,
        })
    }

    /// Decode the instruction at the start of `data`, which sits at `address`.
    ///
    /// `data` should hold as many bytes as the longest instruction. Bytes past its
    /// end read as zero.
    fn decode(
        slf: &Bound<'_, Self>,
        data: &Bound<'_, PyBytes>,
        address: &Bound<'_, PyInt>,
        #[pyo3(from_py_with = context_from)] context: Context,
    ) -> PyResult<Decoded> {
        let at = address.extract().map_err(|_| {
            DecodeError::new_err(format!("no instruction can have the address {address}"))
        })?;
        let instruction =
            run(|| ouro_sleigh::decoder::decode(&slf.get().image, data.as_bytes(), at, context))?;
        Ok(Decoded {
            decoder: slf.clone().unbind(),
            data: data.clone().unbind(),
            address: at,
            length: instruction.length(),
            instruction,
        })
    }
}

/// Run a step of the decoder, and raise what stops it: a [`DecodeError`] where the
/// bytes are no instruction, and a `ValueError` where the language is damaged.
///
/// An image that `sleigh/image.py` did not write may cause a panic. It is raised
/// as a `ValueError` too, since Python's own exception for a panic is no `Exception`.
pub(crate) fn run<T>(step: impl FnOnce() -> Result<T, Stop>) -> PyResult<T> {
    match catch_unwind(AssertUnwindSafe(step)) {
        Ok(done) => done.map_err(|stop| match stop {
            Stop::Invalid(text) => DecodeError::new_err(text),
            Stop::Damaged(_) => PyValueError::new_err(stop.to_string()),
        }),
        Err(_) => Err(PyValueError::new_err(
            "the decoder failed: a fault of its own, or of the language",
        )),
    }
}

/// What a whole number stands for as a context.
///
/// Reading 128 bits takes Python several steps, so 64 are tried first.
pub(crate) fn context_from(value: &Bound<'_, PyAny>) -> PyResult<Context> {
    Ok(Context(match value.extract::<u64>() {
        Ok(bits) => bits.into(),
        Err(_) => value.extract::<u128>()?,
    }))
}

/// A context as Python sees it: a whole number.
pub(crate) fn context_number(py: Python<'_>, context: Context) -> PyResult<Bound<'_, PyInt>> {
    Ok(match u64::try_from(context.0) {
        Ok(bits) => bits.into_pyobject(py)?,
        Err(_) => context.0.into_pyobject(py)?,
    })
}

/// A change of the context elsewhere, as Python sees it: where, which bits,
/// and what they become.
type Committed<'py> = (u64, Bound<'py, PyInt>, Bound<'py, PyInt>);

/// One decoded instruction. P-code and text are produced when asked for.
#[pyclass(frozen, module = "_ouro")]
pub struct Decoded {
    decoder: Py<Decoder>,
    data: Py<PyBytes>,
    /// Where the instruction sits.
    #[pyo3(get)]
    address: u64,
    /// How many bytes it takes.
    #[pyo3(get)]
    length: u32,
    instruction: Instruction,
}

#[pymethods]
impl Decoded {
    /// The context after the instruction's own changes to it.
    #[getter]
    fn context<'py>(&self, py: Python<'py>) -> PyResult<Bound<'py, PyInt>> {
        context_number(py, self.instruction.context())
    }

    /// What the instruction changes in the context of code elsewhere: for each
    /// change the address of that code, the bits that change and their values.
    #[getter]
    fn commits<'py>(&self, py: Python<'py>) -> PyResult<Vec<Committed<'py>>> {
        let commits = self.instruction.commits().iter();
        commits
            .map(|commit| {
                let mask = context_number(py, commit.mask)?;
                Ok((commit.address, mask, context_number(py, commit.value)?))
            })
            .collect()
    }

    /// The instruction's p-code: a new list of `RawPcodeOp`.
    fn pcode<'py>(&self, py: Python<'py>) -> PyResult<Bound<'py, PyList>> {
        // Taken, not borrowed: making the objects below runs Python code,
        // which may lift another instruction before this one is done.
        let mut ops = SPARE_OPS.take();
        let emitted = self.ask(py, |instruction, image, data, address| {
            instruction.pcode(image, data, address, &mut ops)
        });
        let answer = emitted.and_then(|()| self.decoder.get().objects.list(py, &ops));
        ops.clear();
        SPARE_OPS.set(ops);
        answer
    }

    /// The instruction's mnemonic.
    fn mnemonic(&self, py: Python<'_>) -> PyResult<String> {
        self.ask(py, Instruction::mnemonic)
    }

    /// The disassembly: the mnemonic, a space and the operands.
    fn text(&self, py: Python<'_>) -> PyResult<String> {
        self.ask(py, Instruction::text)
    }

    /// What stands after the mnemonic: a list of the operands, each an `Operand`,
    /// and of the text around them.
    fn printed<'py>(&self, py: Python<'py>) -> PyResult<Bound<'py, PyList>> {
        let printed = PyList::empty(py);
        for piece in self.ask(py, Instruction::printed)? {
            match piece {
                Printed::Text(text) => printed.append(text)?,
                Printed::Operand(operand) => printed.append(self.operand(py, operand)?)?,
            }
        }
        Ok(printed)
    }

    /// Where control can go: what each operation that sends it elsewhere does, and
    /// each label, as Ghidra's flags; then the address that each branch and call
    /// out of the instruction names, or `None` for one that is not in memory.
    fn flows(&self, py: Python<'_>) -> PyResult<(Vec<u32>, Vec<Option<u64>>)> {
        let flows = self.ask(py, Instruction::flows)?;
        let kinds = flows.kinds.into_iter().map(|kind| kind as u32);
        Ok((kinds.collect(), flows.targets))
    }
}

/// One operand, as an instruction prints it.
#[pyclass(frozen, get_all, module = "_ouro")]
pub struct Operand {
    /// What it prints: text, and a `Varnode` for each register, address and number.
    shown: Py<PyList>,
    /// What it stands for in p-code. `None` where its constructor exports nothing.
    handle: Option<Py<Handle>>,
    /// Whether the specification says that it is an address in code.
    code: bool,
    /// Whether a computed branch or call goes where it points.
    indirect: bool,
}

/// What an operand stands for in p-code, field by field as Ghidra has it.
///
/// Where `offset_space` is `None` it is the varnode `value` in `space`, or a
/// number. Else it is memory in `space`, at the address that is held by the
/// varnode (`offset_space`, `value`, `offset_size`), and the p-code loads it
/// into the temporary (`temp_space`, `temp_offset`).
#[pyclass(frozen, get_all, module = "_ouro")]
pub struct Handle {
    space: u32,
    value: i128,
    size: i128,
    offset_space: Option<u32>,
    offset_size: i128,
    temp_space: u32,
    temp_offset: i128,
}

impl From<decoder::Handle> for Handle {
    fn from(handle: decoder::Handle) -> Self {
        let pointer = handle.pointer;
        Self {
            space: handle.space,
            value: handle.value,
            size: handle.size,
            offset_space: pointer.map(|pointer| pointer.space),
            offset_size: pointer.map_or(0, |pointer| pointer.size),
            temp_space: pointer.map_or(0, |pointer| pointer.temp_space),
            temp_offset: pointer.map_or(0, |pointer| pointer.temp_offset),
        }
    }
}

impl Decoded {
    fn operand(&self, py: Python<'_>, operand: decoder::Operand) -> PyResult<Operand> {
        let shown = PyList::empty(py);
        for thing in operand.shown {
            match thing {
                Shown::Text(text) => shown.append(text)?,
                Shown::Value(varnode) => {
                    shown.append(self.decoder.get().objects.varnode(py, &varnode)?)?;
                }
            }
        }
        let handle = operand
            .handle
            .map(|handle| Py::new(py, Handle::from(handle)));
        Ok(Operand {
            shown: shown.unbind(),
            handle: handle.transpose()?,
            code: operand.code,
            indirect: operand.indirect,
        })
    }

    /// Ask something of the instruction, which looks again at what it was decoded from.
    fn ask<T>(
        &self,
        py: Python<'_>,
        question: impl FnOnce(&Instruction, &image::Image, &[u8], u64) -> Result<T, Stop>,
    ) -> PyResult<T> {
        let (image, data) = (&self.decoder.get().image, self.data.as_bytes(py));
        run(|| question(&self.instruction, image, data, self.address))
    }
}
