//! The instruction decoder: `Image`, `Decoder` and `Decoded`.
//!
//! `Decoder.decode` takes the place of `ouroboros.sleigh.decoder.decode` for
//! one language, and `Decoded` the place of that module's class of the same
//! name. What they compute is `ouro_sleigh::decoder`.

use std::cell::Cell;
use std::panic::{AssertUnwindSafe, catch_unwind};
use std::sync::Arc;
use std::sync::atomic::{AtomicU64, Ordering};

use ouro_sleigh::context::Context;
use ouro_sleigh::decoder::{Instruction, Stop};
use ouro_sleigh::image;
use ouro_sleigh::pcode::PcodeOp;
use pyo3::exceptions::PyValueError;
use pyo3::intern;
use pyo3::prelude::*;
use pyo3::types::{PyBytes, PyInt, PyString, PyType};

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

/// How often a decoder answered itself, and how often it asked the Python.
#[derive(Default)]
struct Counts {
    decoded: AtomicU64,
    asked_python: AtomicU64,
    faults: AtomicU64,
}

/// Decodes the instructions of one language.
#[pyclass(frozen, module = "_ouro")]
pub struct Decoder {
    image: Arc<image::Image>,
    /// The Python decoder of the same language: `reference(data, address, context, next2)`.
    reference: Py<PyAny>,
    /// `ouroboros.sleigh.language.DecodeError`.
    decode_error: Py<PyType>,
    objects: Objects,
    counts: Counts,
}

#[pymethods]
impl Decoder {
    #[new]
    fn new(
        py: Python<'_>,
        image: &Bound<'_, Image>,
        reference: Py<PyAny>,
        decode_error: Py<PyType>,
        varnode_class: Py<PyAny>,
        op_class: Py<PyAny>,
    ) -> PyResult<Self> {
        Ok(Self {
            image: Arc::clone(&image.get().inner),
            reference,
            decode_error,
            objects: Objects::new(py, varnode_class, op_class)?,
            counts: Counts::default(),
        })
    }

    /// Decode the instruction at the start of `data`, which sits at `address`.
    ///
    /// Takes what `ouroboros.sleigh.decoder.decode` takes after its language,
    /// and gives a `Decoded` of this module or, when the Python was asked, of
    /// that one. The two answer the same questions the same way.
    #[pyo3(signature = (data, address, context, next2=None))]
    fn decode<'py>(
        slf: &Bound<'py, Self>,
        data: &Bound<'py, PyAny>,
        address: &Bound<'py, PyAny>,
        context: &Bound<'py, PyAny>,
        next2: Option<&Bound<'py, PyAny>>,
    ) -> PyResult<Bound<'py, PyAny>> {
        let (py, this) = (slf.py(), slf.get());
        let Some((bytes, address_number, context_number)) =
            plain_arguments(data, address, context, next2)
        else {
            return this.ask_python(py, (data, address, context, next2));
        };
        let decoded = this.guarded(|| {
            ouro_sleigh::decoder::decode(
                &this.image,
                bytes.as_bytes(),
                address_number,
                context_number,
            )
        });
        match decoded {
            Ok(instruction) => {
                let decoded = Decoded {
                    decoder: slf.clone().unbind(),
                    data: bytes.clone().unbind(),
                    address: address_number,
                    length: instruction.length(),
                    given_context: context_number,
                    instruction,
                };
                Ok(Bound::new(py, decoded)?.into_any())
            }
            Err(Stop::Invalid(text)) => Err(this.invalid(py, text)),
            Err(Stop::Unsupported(_)) => this.ask_python(py, (data, address, context, next2)),
        }
    }

    /// How many questions this decoder answered itself, how many it handed to
    /// the Python, and how many of those because of a fault of its own.
    fn counts(&self) -> (u64, u64, u64) {
        let read = |count: &AtomicU64| count.load(Ordering::Relaxed);
        (
            read(&self.counts.decoded),
            read(&self.counts.asked_python),
            read(&self.counts.faults),
        )
    }
}

impl Decoder {
    /// Run a step of the twin. A panic in it becomes a question for the Python.
    fn guarded<T>(&self, step: impl FnOnce() -> Result<T, Stop>) -> Result<T, Stop> {
        let result = catch_unwind(AssertUnwindSafe(step)).unwrap_or_else(|_| {
            self.counts.faults.fetch_add(1, Ordering::Relaxed);
            Err(Stop::Unsupported("the compiled decoder failed"))
        });
        if result.is_ok() {
            self.counts.decoded.fetch_add(1, Ordering::Relaxed);
        }
        result
    }

    /// Decode with the Python decoder instead.
    fn ask_python<'py, A>(&self, py: Python<'py>, arguments: A) -> PyResult<Bound<'py, PyAny>>
    where
        A: pyo3::call::PyCallArgs<'py>,
    {
        self.counts.asked_python.fetch_add(1, Ordering::Relaxed);
        self.reference.bind(py).call1(arguments)
    }

    /// The `DecodeError` the Python raises for bytes that are not an instruction.
    fn invalid(&self, py: Python<'_>, text: String) -> PyErr {
        PyErr::from_type(self.decode_error.bind(py).clone(), (text,))
    }
}

/// What a whole number stands for as a context, when the register can hold it.
///
/// Reading 128 bits takes Python several steps, so 64 are tried first.
pub(crate) fn context_from(value: &Bound<'_, PyAny>) -> Option<Context> {
    let number = value.cast_exact::<PyInt>().ok()?;
    let bits = match number.extract::<u64>() {
        Ok(bits) => bits.into(),
        Err(_) => number.extract::<u128>().ok()?,
    };
    Some(Context(bits))
}

/// A context as the Python has it: a whole number.
fn context_number(py: Python<'_>, context: Context) -> PyResult<Bound<'_, PyInt>> {
    Ok(match u64::try_from(context.0) {
        Ok(bits) => bits.into_pyobject(py)?,
        Err(_) => context.0.into_pyobject(py)?,
    })
}

/// A change of the context elsewhere, as the Python has it: where, which bits,
/// and what they become.
type Committed<'py> = (u64, Bound<'py, PyInt>, Bound<'py, PyInt>);

/// The arguments of `decode` as this decoder takes them, when they are of the
/// plain kinds it takes: `bytes`, an address of 64 bits, a context of 128, and
/// no `next2`. Anything else is the Python's.
fn plain_arguments<'a, 'py>(
    data: &'a Bound<'py, PyAny>,
    address: &Bound<'py, PyAny>,
    context: &Bound<'py, PyAny>,
    next2: Option<&Bound<'py, PyAny>>,
) -> Option<(&'a Bound<'py, PyBytes>, u64, Context)> {
    if next2.is_some() {
        return None;
    }
    Some((
        data.cast_exact::<PyBytes>().ok()?,
        address.cast_exact::<PyInt>().ok()?.extract().ok()?,
        context_from(context)?,
    ))
}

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
    /// The context it was decoded in, which the Python needs when it is asked.
    given_context: Context,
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
    fn pcode<'py>(&self, py: Python<'py>) -> PyResult<Bound<'py, PyAny>> {
        let decoder = self.decoder.get();
        // Taken, not borrowed: making the objects below runs Python code,
        // which may lift another instruction before this one is done.
        let mut ops = SPARE_OPS.take();
        let emitted = decoder.guarded(|| {
            self.instruction.pcode(
                &decoder.image,
                self.data.as_bytes(py),
                self.address,
                &mut ops,
            )
        });
        let answer = match emitted {
            Ok(()) => decoder.objects.list(py, &ops).map(Bound::into_any),
            Err(stop) => self.instead(py, stop, intern!(py, "pcode")),
        };
        ops.clear();
        SPARE_OPS.set(ops);
        answer
    }

    /// The instruction's mnemonic.
    fn mnemonic<'py>(&self, py: Python<'py>) -> PyResult<Bound<'py, PyAny>> {
        let decoder = self.decoder.get();
        let printed = decoder.guarded(|| {
            self.instruction
                .mnemonic(&decoder.image, self.data.as_bytes(py), self.address)
        });
        match printed {
            Ok(text) => Ok(PyString::new(py, &text).into_any()),
            Err(stop) => self.instead(py, stop, intern!(py, "mnemonic")),
        }
    }

    /// The disassembly: the mnemonic, a space and the operands.
    fn text<'py>(&self, py: Python<'py>) -> PyResult<Bound<'py, PyAny>> {
        let decoder = self.decoder.get();
        let printed = decoder.guarded(|| {
            self.instruction
                .text(&decoder.image, self.data.as_bytes(py), self.address)
        });
        match printed {
            Ok(text) => Ok(PyString::new(py, &text).into_any()),
            Err(stop) => self.instead(py, stop, intern!(py, "text")),
        }
    }
}

impl Decoded {
    /// What to give when the twin stopped: the Python's error, or the answer
    /// of the Python's own `Decoded` for the same instruction.
    fn instead<'py>(
        &self,
        py: Python<'py>,
        stop: Stop,
        method: &Bound<'py, PyString>,
    ) -> PyResult<Bound<'py, PyAny>> {
        let decoder = self.decoder.get();
        match stop {
            Stop::Invalid(text) => Err(decoder.invalid(py, text)),
            Stop::Unsupported(_) => {
                let context = context_number(py, self.given_context)?;
                decoder
                    .ask_python(py, (self.data.bind(py), self.address, context))?
                    .call_method0(method)
            }
        }
    }
}
