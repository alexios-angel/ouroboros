//! Makes the Python objects that p-code is: `Varnode` and `RawPcodeOp`.
//!
//! Both are named tuples and cannot change, so one object can stand wherever
//! an equal one is needed. Each distinct varnode and operation is therefore
//! made once and handed out again, which is most of what makes the compiled
//! decoder fast: a program has far fewer distinct operations than operations.

use std::sync::{Mutex, MutexGuard, PoisonError};

use ouro_sleigh::pcode::{PcodeOp, Varnode};
use pyo3::prelude::*;
use pyo3::types::{PyList, PyTuple};
use rustc_hash::FxHashMap;
use smallvec::SmallVec;

// ponytail: a cache that is emptied when full. One that dropped the least
// used entries would keep more hits on a very large program; measure first.
const MAX_VARNODES: usize = 1 << 16;
const MAX_OPS: usize = 1 << 17;

/// The classes of `ouroboros.sleigh.types`, and the objects made of them so far.
pub struct Objects {
    /// `tuple.__new__`, which is how a named tuple's own `__new__` makes one.
    tuple_new: Py<PyAny>,
    varnode_class: Py<PyAny>,
    op_class: Py<PyAny>,
    made: Mutex<Made>,
}

#[derive(Default)]
struct Made {
    varnodes: FxHashMap<Varnode, Py<PyAny>>,
    ops: FxHashMap<PcodeOp, Py<PyAny>>,
}

impl Objects {
    pub fn new(py: Python<'_>, varnode_class: Py<PyAny>, op_class: Py<PyAny>) -> PyResult<Self> {
        let tuple_new = py.get_type::<PyTuple>().getattr("__new__")?.unbind();
        Ok(Self {
            tuple_new,
            varnode_class,
            op_class,
            made: Mutex::default(),
        })
    }

    /// A new Python list of the `RawPcodeOp` objects for `ops`.
    pub fn list<'py>(&self, py: Python<'py>, ops: &[PcodeOp]) -> PyResult<Bound<'py, PyList>> {
        // One look under the lock for everything made before; what is missing
        // is made afterwards, because making an object runs Python code, and
        // that must not happen while the lock is held.
        let mut items: SmallVec<[Option<Py<PyAny>>; 16]> = {
            let made = self.made();
            ops.iter()
                .map(|op| made.ops.get(op).map(|object| object.clone_ref(py)))
                .collect()
        };
        for (item, op) in items.iter_mut().zip(ops) {
            if item.is_none() {
                *item = Some(self.make_op(py, op)?);
            }
        }
        PyList::new(
            py,
            items
                .into_iter()
                .map(|item| item.expect("every missing item was just made")),
        )
    }

    fn make_op(&self, py: Python<'_>, op: &PcodeOp) -> PyResult<Py<PyAny>> {
        let output = match &op.output {
            Some(varnode) => self.varnode(py, varnode)?,
            None => py.None(),
        };
        let inputs: SmallVec<[Py<PyAny>; 4]> = op
            .inputs
            .iter()
            .map(|varnode| self.varnode(py, varnode))
            .collect::<PyResult<_>>()?;
        let fields = (op.opcode.number(), output, PyTuple::new(py, inputs)?).into_pyobject(py)?;
        let object = self.named_tuple(&self.op_class, fields)?;
        let mut made = self.made();
        if made.ops.len() >= MAX_OPS {
            made.ops.clear();
        }
        made.ops.insert(op.clone(), object.clone_ref(py));
        Ok(object)
    }

    pub fn varnode(&self, py: Python<'_>, varnode: &Varnode) -> PyResult<Py<PyAny>> {
        if let Some(object) = self.made().varnodes.get(varnode) {
            return Ok(object.clone_ref(py));
        }
        let fields = (varnode.space, varnode.offset, varnode.size).into_pyobject(py)?;
        let object = self.named_tuple(&self.varnode_class, fields)?;
        let mut made = self.made();
        if made.varnodes.len() >= MAX_VARNODES {
            made.varnodes.clear();
        }
        made.varnodes.insert(*varnode, object.clone_ref(py));
        Ok(object)
    }

    /// `class(*fields)` for a named tuple class, without running its Python-level `__new__`.
    fn named_tuple(&self, class: &Py<PyAny>, fields: Bound<'_, PyTuple>) -> PyResult<Py<PyAny>> {
        let py = fields.py();
        Ok(self.tuple_new.bind(py).call1((class, fields))?.unbind())
    }

    fn made(&self) -> MutexGuard<'_, Made> {
        // The maps hold only finished objects, so one left behind by a thread
        // that panicked is still good.
        self.made.lock().unwrap_or_else(PoisonError::into_inner)
    }
}
