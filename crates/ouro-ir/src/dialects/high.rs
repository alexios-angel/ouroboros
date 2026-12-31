//! What a program knows by name.

use crate::attribute::Name;

dialect! {
    /// What is known by name: objects of the stack frame and of the program,
    /// functions, and the fields of structures.
    High {
        /// The address of an object that lives in the stack frame. `offset`
        /// is counted from the stack pointer on entry.
        Var { offset: i64, size: i64 } = "high.var" () -> ("result"), Computes;
        /// The address of something in the program: a global, a function, a
        /// string. `text` is that of a string. `offset` and `size` are of a
        /// global object: how far past its start the address is, and how
        /// long it is.
        Symbol {
            address: u64,
            symbol: Name,
            text: Option<Name>,
            offset: Option<i64>,
            size: Option<i64>,
        } = "high.symbol" () -> ("result"), Computes;
        /// A call of a function known by name, with the arguments it really
        /// takes. `reals` says which of them are floating-point numbers.
        Call { callee: Name, reals: Option<Vec<u32>>, returns_real: bool }
            = "high.call" ("*arguments") -> ("*res"), Acts;
        /// A value used as a pointer to things `pointee` bytes wide.
        PtrCast { pointee: i64 } = "high.ptr_cast" ("input") -> ("result"), Computes;
        /// The address `offset` bytes into what `base` points at.
        FieldAccess { offset: i64 } = "high.field_access" ("base") -> ("result"), Computes;
        /// The address of an element of an array of elements `scale` bytes wide.
        ArrayIndex { scale: i64 } = "high.array_index" ("base", "index") -> ("result"), Computes;
        /// A value the operating system gives a name to, such as the thread's
        /// block. `text` is how C writes it, and `structure` what it points at.
        Named { text: Name, structure: Name } = "high.named" () -> ("result"), Computes;
        /// The address of a named field of the structure `base` points at.
        /// `alias` is how C writes the reading of it, when it has a name for
        /// just that, and `target` the structure the field points at.
        Member { field: Name, size: i64, alias: Name, target: Name, real: bool }
            = "high.member" ("base") -> ("result"), Computes;
    }
}

impl High {
    /// A call of the function of a name, none of whose arguments is known to
    /// be a floating-point number.
    #[must_use]
    pub fn call(callee: Name) -> Self {
        Self::Call {
            callee,
            reals: None,
            returns_real: false,
        }
    }
}
