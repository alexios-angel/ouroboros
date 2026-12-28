//! Bit-vector expressions and the questions about them, for
//! `ouroboros.solver`.

use num_bigint::{BigInt, BigUint};
use ouro_solver::{Answer, Binary, Bits, Model, Node};
use pyo3::IntoPyObjectExt;
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyFrozenSet, PyTuple};

/// A table of expressions. Building one that is in it gives the same object.
///
/// What builds an expression raises `ValueError` when the widths don't fit.
// ponytail: a table and its objects hold each other, so neither is ever freed.
// `ouroboros.solver.expr` makes one table and keeps it; add `__traverse__`
// once somebody makes more.
#[pyclass(module = "ouroboros._ouro")]
#[derive(Default)]
pub struct Exprs {
    exprs: ouro_solver::Exprs,
    /// The object of each expression that Python has seen, by its number.
    objects: Vec<Option<Py<Expr>>>,
}

/// One expression. It never changes.
#[pyclass(frozen, module = "ouroboros._ouro")]
pub struct Expr {
    expr: ouro_solver::Expr,
    table: Py<Exprs>,
}

type Made = PyResult<Py<Expr>>;

fn fits(holds: bool, what: &'static str) -> PyResult<()> {
    if holds {
        Ok(())
    } else {
        Err(PyValueError::new_err(what))
    }
}

/// A number as Python has it.
fn number<'py>(py: Python<'py>, bits: &Bits) -> PyResult<Bound<'py, PyAny>> {
    match bits.to_u64() {
        Some(small) => Ok(small.into_pyobject(py)?.into_any()),
        None => bits.to_biguint().into_bound_py_any(py),
    }
}

/// The lowest bits of a Python number.
fn bits(number: &Bound<'_, PyAny>, width: u32) -> PyResult<Bits> {
    match number.extract::<u64>() {
        Ok(small) => Ok(Bits::new(width, small)),
        Err(_) => Ok(Bits::from_bigint(width, &number.extract::<BigInt>()?)),
    }
}

fn model<'py>(py: Python<'py>, model: &Model) -> PyResult<Bound<'py, PyDict>> {
    let found = PyDict::new(py);
    for (name, bits) in model {
        found.set_item(&**name, number(py, bits)?)?;
    }
    Ok(found)
}

impl Exprs {
    fn object(slf: &Bound<'_, Self>, expr: ouro_solver::Expr) -> Made {
        let (py, at) = (slf.py(), expr.index());
        let mut table = slf.borrow_mut();
        if table.objects.len() <= at {
            table.objects.resize_with(at + 1, || None);
        }
        if let Some(object) = &table.objects[at] {
            return Ok(object.clone_ref(py));
        }
        let table_object = slf.clone().unbind();
        let object = Py::new(
            py,
            Expr {
                expr,
                table: table_object,
            },
        )?;
        table.objects[at] = Some(object.clone_ref(py));
        Ok(object)
    }

    /// The expressions behind some objects.
    fn own<const N: usize>(
        slf: &Bound<'_, Self>,
        objects: [&Expr; N],
    ) -> PyResult<[ouro_solver::Expr; N]> {
        let ours = objects.iter().all(|object| object.table.is(slf));
        fits(ours, "an expression of another table")?;
        Ok(objects.map(|object| object.expr))
    }

    /// The same for whatever Python can go through.
    fn all(slf: &Bound<'_, Self>, objects: &Bound<'_, PyAny>) -> PyResult<Vec<ouro_solver::Expr>> {
        let own = |object: PyResult<Bound<'_, PyAny>>| {
            Ok(Self::own(slf, [object?.cast::<Expr>()?.get()])?[0])
        };
        objects.try_iter()?.map(own).collect()
    }

    fn width(slf: &Bound<'_, Self>, expr: ouro_solver::Expr) -> u32 {
        slf.borrow().exprs.width(expr)
    }

    fn build(
        slf: &Bound<'_, Self>,
        build: impl FnOnce(&mut ouro_solver::Exprs) -> ouro_solver::Expr,
    ) -> Made {
        let made = build(&mut slf.borrow_mut().exprs);
        Self::object(slf, made)
    }
}

#[pymethods]
impl Exprs {
    #[new]
    fn new() -> Self {
        Self::default()
    }

    /// The lowest `width` bits of a number.
    #[pyo3(name = "const")]
    fn constant(slf: &Bound<'_, Self>, value: &Bound<'_, PyAny>, width: u32) -> Made {
        fits(width > 0, "a number of no bits")?;
        let number = bits(value, width)?;
        Self::build(slf, |exprs| exprs.constant(number))
    }

    /// A number nothing is known of, by its name.
    fn var(slf: &Bound<'_, Self>, name: &str, width: u32) -> Made {
        fits(width > 0, "an unknown of no bits")?;
        Self::build(slf, |exprs| exprs.unknown(name, width))
    }

    /// `op` is the name of the operation: `add`, `sub`, `mul`, `and`, `or`, `xor`, `shl`,
    /// `lshr`, `ashr`, `udiv`, `urem`, `eq`, `ult` or `slt`.
    fn binary(slf: &Bound<'_, Self>, op: &str, a: &Bound<'_, Expr>, b: &Bound<'_, Expr>) -> Made {
        let op = Binary::from_name(op);
        let op = op.ok_or_else(|| PyValueError::new_err("no operation on two numbers"))?;
        let [a, b] = Self::own(slf, [a.get(), b.get()])?;
        let same = Self::width(slf, a) == Self::width(slf, b);
        fits(same, "two sides of different widths")?;
        Self::build(slf, |exprs| exprs.binary(op, a, b))
    }

    /// Every bit turned.
    #[pyo3(name = "not_")]
    fn not(slf: &Bound<'_, Self>, a: &Bound<'_, Expr>) -> Made {
        let [a] = Self::own(slf, [a.get()])?;
        Self::build(slf, |exprs| exprs.not(a))
    }

    fn neg(slf: &Bound<'_, Self>, a: &Bound<'_, Expr>) -> Made {
        let [a] = Self::own(slf, [a.get()])?;
        Self::build(slf, |exprs| exprs.negate(a))
    }

    /// `then` where `test` is one, else `other`.
    fn ite(
        slf: &Bound<'_, Self>,
        test: &Bound<'_, Expr>,
        then: &Bound<'_, Expr>,
        other: &Bound<'_, Expr>,
    ) -> Made {
        let [test, then, other] = Self::own(slf, [test.get(), then.get(), other.get()])?;
        let same = Self::width(slf, then) == Self::width(slf, other);
        let fit = same && Self::width(slf, test) == 1;
        fits(
            fit,
            "a test of more than one bit, or two ways of different widths",
        )?;
        Self::build(slf, |exprs| exprs.ite(test, then, other))
    }

    /// The `width` bits of `a` from bit `low` up.
    fn extract(slf: &Bound<'_, Self>, a: &Bound<'_, Expr>, low: u32, width: u32) -> Made {
        let [a] = Self::own(slf, [a.get()])?;
        let end = low.checked_add(width);
        let inside = end.is_some_and(|end| end <= Self::width(slf, a));
        fits(width > 0 && inside, "a part of what has fewer bits")?;
        Self::build(slf, |exprs| exprs.extract(a, low, width))
    }

    fn concat(slf: &Bound<'_, Self>, high: &Bound<'_, Expr>, low: &Bound<'_, Expr>) -> Made {
        let [high, low] = Self::own(slf, [high.get(), low.get()])?;
        Self::build(slf, |exprs| exprs.concat(high, low))
    }

    fn zext(slf: &Bound<'_, Self>, a: &Bound<'_, Expr>, width: u32) -> Made {
        let [a] = Self::own(slf, [a.get()])?;
        fits(width >= Self::width(slf, a), "an expression made narrower")?;
        Self::build(slf, |exprs| exprs.zero_extend(a, width))
    }

    fn sext(slf: &Bound<'_, Self>, a: &Bound<'_, Expr>, width: u32) -> Made {
        let [a] = Self::own(slf, [a.get()])?;
        fits(width >= Self::width(slf, a), "an expression made narrower")?;
        Self::build(slf, |exprs| exprs.sign_extend(a, width))
    }

    /// Every expression under `roots`, each after its operands.
    fn post_order(slf: &Bound<'_, Self>, roots: &Bound<'_, PyAny>) -> PyResult<Vec<Py<Expr>>> {
        let order = slf.borrow().exprs.post_order(&Self::all(slf, roots)?);
        order
            .into_iter()
            .map(|expr| Self::object(slf, expr))
            .collect()
    }

    /// The value of each root when every unknown has the value `model` gives it, or zero.
    fn evaluate<'py>(
        slf: &Bound<'py, Self>,
        roots: &Bound<'_, PyAny>,
        model: &Bound<'py, PyDict>,
    ) -> PyResult<Vec<Bound<'py, PyAny>>> {
        let (table, roots) = (slf.borrow(), Self::all(slf, roots)?);
        let mut given = Model::new();
        for (name, width) in table.exprs.unknowns(&roots) {
            if let Some(value) = model.get_item(name)? {
                given.insert(name.into(), bits(&value, width)?);
            }
        }
        let found = table.exprs.evaluate(&roots, &given);
        found.iter().map(|bits| number(slf.py(), bits)).collect()
    }

    /// The width of every unknown under `roots`.
    fn unknowns<'py>(
        slf: &Bound<'py, Self>,
        roots: &Bound<'_, PyAny>,
    ) -> PyResult<Bound<'py, PyDict>> {
        let (table, roots) = (slf.borrow(), Self::all(slf, roots)?);
        table.exprs.unknowns(&roots).into_pyobject(slf.py())
    }

    /// Masks of the bits of `root` that are surely zero and surely one.
    fn known_bits(slf: &Bound<'_, Self>, root: &Bound<'_, Expr>) -> PyResult<(BigUint, BigUint)> {
        let [root] = Self::own(slf, [root.get()])?;
        let known = slf.borrow().exprs.known_bits(root);
        Ok((known.zeros.to_biguint(), known.ones.to_biguint()))
    }

    /// The first of a few simple choices of values with which all conditions hold.
    fn guess<'py>(
        slf: &Bound<'py, Self>,
        conditions: &Bound<'_, PyAny>,
    ) -> PyResult<Option<Bound<'py, PyDict>>> {
        let conditions = Self::all(slf, conditions)?;
        let found = slf.borrow().exprs.guess(&conditions);
        found.map(|found| model(slf.py(), &found)).transpose()
    }

    /// Whether single bits show that the conditions never hold together.
    fn is_ruled_out(slf: &Bound<'_, Self>, conditions: &Bound<'_, PyAny>) -> PyResult<bool> {
        let conditions = Self::all(slf, conditions)?;
        Ok(slf.borrow().exprs.is_ruled_out(&conditions))
    }

    /// Ask Zorn whether the conditions can hold together, for this many of its steps. Gives
    /// the answer and, with `sat`, a value for every unknown.
    fn search<'py>(
        slf: &Bound<'py, Self>,
        conditions: &Bound<'_, PyAny>,
        steps: u64,
    ) -> PyResult<(&'static str, Bound<'py, PyDict>)> {
        let (py, conditions) = (slf.py(), Self::all(slf, conditions)?);
        let table = slf.borrow();
        let exprs = &table.exprs;
        let (status, found) = match py.detach(|| exprs.search(&conditions, steps)) {
            Answer::Sat(model) => ("sat", model),
            Answer::Unsat => ("unsat", Model::new()),
            Answer::Unknown => ("unknown", Model::new()),
        };
        Ok((status, model(py, &found)?))
    }
}

#[pymethods]
impl Expr {
    /// What it is called: `const`, `var` or the name of an operation.
    #[getter]
    fn op(&self, py: Python<'_>) -> &'static str {
        self.table.borrow(py).exprs.node(self.expr).name()
    }

    #[getter]
    fn width(&self, py: Python<'_>) -> u32 {
        self.table.borrow(py).exprs.width(self.expr)
    }

    #[getter]
    fn args<'py>(&self, py: Python<'py>) -> PyResult<Bound<'py, PyTuple>> {
        let table = self.table.bind(py);
        let operands = table.borrow().exprs.node(self.expr).operands();
        let objects: Vec<Py<Expr>> = operands
            .map(|operand| Exprs::object(table, operand))
            .collect::<PyResult<_>>()?;
        PyTuple::new(py, objects)
    }

    /// The number of a constant, the name of an unknown, the lowest bit of a part.
    #[getter]
    fn value<'py>(&self, py: Python<'py>) -> PyResult<Option<Bound<'py, PyAny>>> {
        Ok(match self.table.borrow(py).exprs.node(self.expr) {
            Node::Const(bits) => Some(number(py, bits)?),
            Node::Unknown { name, .. } => Some(name.into_pyobject(py)?.into_any()),
            Node::Extract { low, .. } => Some(low.into_pyobject(py)?.into_any()),
            Node::Binary(..)
            | Node::Not(_)
            | Node::Ite(..)
            | Node::Concat(..)
            | Node::ZeroExtend(..)
            | Node::SignExtend(..) => None,
        })
    }

    /// Its place in the order in which expressions were first built.
    #[getter]
    fn number(&self) -> usize {
        self.expr.index()
    }

    /// The names of the unknowns it is made from.
    #[getter]
    fn names<'py>(&self, py: Python<'py>) -> PyResult<Bound<'py, PyFrozenSet>> {
        PyFrozenSet::new(
            py,
            self.table.borrow(py).exprs.unknowns(&[self.expr]).keys(),
        )
    }

    #[getter]
    fn is_const(&self, py: Python<'_>) -> bool {
        self.table.borrow(py).exprs.number(self.expr).is_some()
    }

    /// The number of a constant.
    #[getter]
    #[pyo3(name = "const")]
    fn constant<'py>(&self, py: Python<'py>) -> PyResult<Bound<'py, PyAny>> {
        match self.table.borrow(py).exprs.number(self.expr) {
            Some(bits) => number(py, bits),
            None => Err(PyValueError::new_err("an expression that is no number")),
        }
    }

    fn __repr__(&self, py: Python<'_>) -> String {
        self.table.borrow(py).exprs.show(self.expr)
    }
}
