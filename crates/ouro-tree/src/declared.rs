//! What a function that is called takes and gives, as it is declared to: by
//! the header of its library, or by what was written of it.

use std::iter;

use ouro_library::printf::{self, Reads, Widths};
use ouro_library::{Function, Held};
use smallvec::SmallVec;

use crate::around::Around;
use crate::tree::{Callee, ExprKind, Exprs, Tree};
use crate::ty::{Ty, Type, Types};

/// What a function gives and takes.
#[derive(Clone, Debug)]
pub(crate) struct Declared {
    pub gives: Ty,
    pub takes: SmallVec<[Ty; 6]>,
    /// The place of the format of `printf` it takes, where it takes one.
    pub format: Option<usize>,
}

impl Declared {
    /// A function that takes nothing.
    pub fn giving(gives: Ty) -> Self {
        Self {
            gives,
            takes: SmallVec::new(),
            format: None,
        }
    }

    /// The type of the address of such a function.
    pub fn address(&self, types: &mut Types) -> Ty {
        let function = types.function(self.gives, &self.takes);
        types.pointer(function)
    }
}

impl Tree {
    /// What the function that this tree is takes and gives.
    pub(crate) fn own_types(&self) -> Declared {
        Declared {
            gives: self.gives,
            takes: self.params.iter().map(|param| self[*param].ty).collect(),
            format: None,
        }
    }

    /// What a function takes and gives. None where nobody declares it.
    pub(crate) fn declared(&mut self, callee: Callee, around: &dyn Around) -> Option<Declared> {
        if let Some(known) = self.called.get(&callee) {
            return known.clone();
        }
        let found = self.find_declared(callee, around);
        self.called.insert(callee, found.clone());
        found
    }

    fn find_declared(&mut self, callee: Callee, around: &dyn Around) -> Option<Declared> {
        let name = callee.library(&self.texts, around);
        if let Some(function) = name.and_then(ouro_library::function) {
            return Some(self.by_header(function));
        }
        let Callee::Function(address) = callee else {
            return None;
        };
        around.prototype(address)?.put_into(self)
    }

    fn by_header(&mut self, function: Function) -> Declared {
        let takes = function.takes().map(|one| self.header_type(one.ty));
        let takes = takes.collect();
        Declared {
            gives: self.header_type(function.gives()),
            takes,
            format: function.format_at(),
        }
    }

    /// A type as a header writes it, with what is known of it: `size_t`,
    /// `const char *`.
    pub(crate) fn header_type(&mut self, ty: ouro_library::Type) -> Ty {
        let text = ty.text();
        if text.contains('(') {
            return self.address_of_unknown(text, text);
        }
        if text.ends_with('*') {
            return self.header_pointer(text);
        }
        let number = match ty.held() {
            Some(Held::Signed(bytes)) => Ty::int(8 * bytes, true),
            Some(Held::Unsigned(bytes)) => Ty::unsigned(8 * bytes),
            Some(Held::Real(bytes)) => Ty::real(8 * bytes),
            // The address of a function by a name of the header's own, as
            // `__compar_fn_t`. What has more bytes than an address, as a list
            // of arguments, is handed over by its own.
            Some(Held::Pointer(..=8)) => return self.address_of_unknown(text, text),
            Some(Held::Pointer(_)) => return self.address_of_unknown("void *", text),
            _ if text == "void" => return Ty::VOID,
            // Nothing is known of it but its name.
            _ => Ty::VOID,
        };
        self.named_type(text, number)
    }

    /// An address as a header writes it: `const char *`, `FILE **`.
    fn header_pointer(&mut self, text: &str) -> Ty {
        let to = text.strip_suffix('*').unwrap_or(text).trim();
        let to = to.strip_prefix("const ").unwrap_or(to);
        let to = to.strip_suffix(" const").unwrap_or(to);
        let to = match to {
            "void" => Ty::VOID,
            "char" => self.named_type(to, Ty::int(8, true)),
            _ if to.ends_with('*') => self.header_pointer(to),
            _ => self.named_type(to, Ty::VOID),
        };
        let pointer = self.types.pointer(to);
        self.named_type(text, pointer)
    }

    /// The address of what no more is known of than its name.
    fn address_of_unknown(&mut self, text: &str, name: &str) -> Ty {
        let to = self.named_type(name, Ty::VOID);
        let pointer = self.types.pointer(to);
        self.named_type(text, pointer)
    }

    fn named_type(&mut self, name: &str, ty: Ty) -> Ty {
        let name = self.texts.add(name);
        self.types.add(Type::Named(name, ty))
    }

    /// How many bits a function of the printf family reads of each of these
    /// arguments, as its format says, which is the one at `format`. That says
    /// nothing of those before it, and of floating-point numbers. None where
    /// its text is not known.
    pub(crate) fn formatted(
        &self,
        arguments: Exprs,
        format: usize,
        widths: Widths,
    ) -> Option<Vec<Option<u32>>> {
        let text = *self.listed(arguments).get(format)?;
        let ExprKind::String(text) = self[text].kind else {
            return None;
        };
        let reads = printf::arguments(self.texts.get(text), widths)?;
        let bits = reads.into_iter().map(|read| match read {
            Reads::Whole(bits) => Some(bits),
            Reads::Real => None,
        });
        Some(iter::repeat_n(None, format + 1).chain(bits).collect())
    }
}
