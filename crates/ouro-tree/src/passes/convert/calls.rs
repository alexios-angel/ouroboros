//! What C makes of calls, and what it takes for the values they hand over.

use ouro_core::Opcode;
use smallvec::SmallVec;

use super::{Convert, Given, INT};
use crate::declared::Declared;
use crate::tree::{Call, CallId, Callee, ExprId, Exprs, Intrinsic};
use crate::ty::{Ty, Type};

impl Convert<'_> {
    pub fn call(&mut self, call: CallId, ty: Ty) -> Given {
        let Call {
            callee, arguments, ..
        } = self.tree[call];
        if let Callee::Value(value) = callee {
            return self.through(value, arguments, ty);
        }
        let Some(found) = self.declared(callee) else {
            self.hand_over(arguments, &[], &[]);
            if !self.is_built_in(callee) {
                self.as_numbers(arguments);
            }
            return self.gives(ty, ty);
        };
        let widths = self.around.widths();
        let format = found.format;
        let read = format.and_then(|format| self.tree.formatted(arguments, format, widths));
        self.hand_over(arguments, &found.takes, &read.unwrap_or_default());
        self.gives(ty, found.gives)
    }

    /// The address of a function, as its header or its own listing declares it.
    /// How the listing declares one that is written later nobody knows yet.
    pub fn function(&mut self, callee: Callee) -> Given {
        let found = self.declared(callee);
        let unknown = matches!(callee, Callee::Function(_)).then(|| Declared::giving(Ty::VOID));
        let types = &mut self.tree.types;
        let found = found.or(unknown);
        Given::exactly(found.map_or(Ty::CODE, |found| found.address(types)))
    }

    fn declared(&mut self, callee: Callee) -> Option<Declared> {
        if callee == Callee::Function(self.entry) {
            return Some(self.tree.own_types());
        }
        self.tree.declared(callee, self.around)
    }

    fn is_built_in(&self, callee: Callee) -> bool {
        let name = callee.library(&self.tree.texts, self.around);
        name.is_some_and(ouro_library::is_built_in)
    }

    /// Have the addresses handed to a function nothing is known of be numbers:
    /// that is what the listing declares it to take.
    fn as_numbers(&mut self, arguments: Exprs) {
        for at in 0..arguments.len() {
            let value = self.tree.listed(arguments)[at];
            if self.is_address(self.given(value).ty) {
                self.cast(value, Ty::unsigned(self.around.widths().address));
            }
        }
    }

    /// A call of an address, which is cast to that of a function of these
    /// types. What holds the address of code is called as it is.
    fn through(&mut self, address: ExprId, arguments: Exprs, ty: Ty) -> Given {
        self.expr(address);
        let types = &self.tree.types;
        if let Type::Pointer(to) = types.get(self.tree[address].ty)
            && let Type::Function(gives, takes) = types.get(to)
        {
            let takes: SmallVec<[Ty; 6]> = SmallVec::from_slice(types.list(takes));
            self.hand_over(arguments, &takes, &[]);
            return self.gives(ty, gives);
        }
        let is_code = self.tree[address].ty == Ty::CODE && self.tree.before_cast(address).is_none();
        if is_code && self.are_plain(arguments, ty) {
            self.hand_over(arguments, &[], &[]);
            return self.gives(ty, Ty::unsigned(64));
        }
        let anywhere = self.anywhere();
        let given = self.tree.listed(arguments).iter();
        let takes = given.map(|value| match self.tree[*value].ty {
            // C has no name for the type of code, so only its address goes on.
            Ty::CODE => anywhere,
            ty => ty,
        });
        let takes = takes.collect();
        let called = Declared {
            takes,
            ..Declared::giving(ty)
        };
        if let Some(inner) = self.tree.before_cast(address) {
            self.tree.put(address, inner);
        }
        let function = called.address(&mut self.tree.types);
        self.cast(address, function);
        self.hand_over(arguments, &called.takes, &[]);
        self.gives(ty, ty)
    }

    /// Whether all that a call takes and gives are addresses and whole numbers
    /// of no more than 64 bits. `ouro.h` says of code that it gives such a one,
    /// and nothing of what it takes.
    fn are_plain(&self, arguments: Exprs, gives: Ty) -> bool {
        let is_plain = |ty: Ty| match ty.whole() {
            Some((bits, _)) => bits <= 64,
            None => ty == Ty::VOID || self.is_address(ty),
        };
        let given = self.tree.listed(arguments).iter();
        is_plain(gives) && given.copied().all(|value| is_plain(self.tree[value].ty))
    }

    /// Go over the arguments, and have each be what the function takes there.
    /// One it does not name is as wide as the function reads it, by `read`.
    fn hand_over(&mut self, arguments: Exprs, takes: &[Ty], read: &[Option<u32>]) {
        for at in 0..arguments.len() {
            let value = self.tree.listed(arguments)[at];
            self.expr(value);
            match takes.get(at) {
                Some(ty) => self.fit(value, *ty),
                None => self.hand_over_unnamed(value, read.get(at).copied().flatten()),
            }
        }
    }

    /// An argument that the function does not name. Where nothing says how much
    /// of it is read, all of it is handed over; what is narrower than an `int`
    /// is as one.
    fn hand_over_unnamed(&mut self, value: ExprId, read: Option<u32>) {
        let ty = self.tree[value].ty;
        if self.is_real(ty) {
            // C makes a `float` a `double` here by itself.
            return self.fit(value, ty);
        }
        let bits = read.unwrap_or(self.bits(ty));
        let given = if bits >= self.bits(ty) {
            self.exact(value).ty
        } else {
            self.given(value).ty
        };
        let handed = self.tree.types.number(given).promoted();
        if !self.is_address(given) && handed.bits() != Some(bits.max(32)) {
            let is_signed = self.tree.types.number(ty).is_signed();
            self.cast(value, Ty::int(bits, is_signed));
        }
    }

    /// What a call gives, where the function is declared to give this.
    fn gives(&self, meant: Ty, declared: Ty) -> Given {
        let ty = self.tree.types.bare(declared);
        let (found, meant) = (self.tree.types.number(ty), self.tree.types.number(meant));
        let is_same = (found.bits(), found.is_signed()) == (meant.bits(), meant.is_signed());
        let is_exact = is_same || self.is_address(ty) || found.bits() < meant.bits();
        Given { ty, is_exact }
    }

    /// An operation the listing has a function for, of numbers as wide as
    /// these.
    pub fn intrinsic(&mut self, name: Intrinsic, values: Exprs, ty: Ty) -> Given {
        for at in 0..values.len() {
            let value = self.tree.listed(values)[at];
            self.expr(value);
            self.fit(value, self.tree[value].ty);
        }
        let counts = matches!(
            name,
            Intrinsic::Computed(Opcode::PopCount | Opcode::LzCount)
        );
        self.unchanged(if counts { INT } else { ty })
    }
}
