//! How C writes a type, and what is declared as one.

use std::fmt::Write as _;

use ouro_tree::{Ty, Type, Types};

use crate::number::decimal;
use ouro_tree::Texts;

/// The types and the texts of a tree.
#[derive(Clone, Copy)]
pub(crate) struct Kinds<'a> {
    pub types: &'a Types,
    pub texts: &'a Texts,
}

impl Kinds<'_> {
    /// Write a type.
    pub(crate) fn spell(self, out: &mut String, ty: Ty) {
        // Writing to a string never fails.
        match self.types.get(ty) {
            Type::Void => out.push_str("void"),
            Type::Int { bits: 1, .. } => out.push_str("bool"),
            Type::Int { bits, signed } => {
                // A number of any other width is kept in the next wider one C
                // has.
                let bits = bits.next_power_of_two().max(8);
                out.push_str(if signed { "int" } else { "uint" });
                decimal(out, u64::from(bits));
                out.push_str("_t");
            }
            Type::Real(32) => out.push_str("float"),
            Type::Real(64) => out.push_str("double"),
            Type::Real(80) => out.push_str("long double"),
            Type::Real(bits) => {
                let _ = write!(out, "_Float{bits}");
            }
            Type::Pointer(to) if self.is_function(to) => {
                self.declare(out, ty, |_| {});
            }
            Type::Pointer(to) => {
                self.spell(out, to);
                out.push_str(if out.ends_with('*') { "*" } else { " *" });
            }
            Type::Array(element, count) => {
                self.spell(out, element);
                let _ = write!(out, "[{count}]");
            }
            Type::Function(..) => self.declare(out, ty, |_| {}),
            Type::Struct(name) => {
                out.push_str("struct ");
                out.push_str(self.texts.get(name));
            }
            Type::Named(name, _) => out.push_str(self.texts.get(name)),
        }
    }

    fn is_function(self, ty: Ty) -> bool {
        matches!(self.types.get(ty), Type::Function(..))
    }

    /// Write what `name` writes declared as a type, from the name outwards as
    /// C reads a declaration, so that an array of pointers to functions is
    /// `uint32_t (*t[3])(uint32_t)`.
    pub(crate) fn declare(self, out: &mut String, ty: Ty, name: impl FnOnce(&mut String)) {
        self.before(out, ty);
        name(out);
        self.after(out, ty);
    }

    /// What stands before the name.
    fn before(self, out: &mut String, ty: Ty) {
        match self.types.get(ty) {
            Type::Array(inner, _) | Type::Function(inner, _) => self.before(out, inner),
            Type::Pointer(to) if self.is_function(to) => {
                self.before(out, to);
                out.push_str("(*");
            }
            _ => {
                self.spell(out, ty);
                if !out.ends_with('*') {
                    out.push(' ');
                }
            }
        }
    }

    /// What stands after the name.
    fn after(self, out: &mut String, ty: Ty) {
        match self.types.get(ty) {
            Type::Array(element, count) => {
                let _ = write!(out, "[{count}]");
                self.after(out, element);
            }
            Type::Function(gives, takes) => {
                out.push('(');
                let takes = self.types.list(takes);
                for (index, taken) in takes.iter().enumerate() {
                    out.push_str(if index == 0 { "" } else { ", " });
                    self.spell(out, *taken);
                }
                out.push_str(if takes.is_empty() { "void)" } else { ")" });
                self.after(out, gives);
            }
            Type::Pointer(to) if self.is_function(to) => {
                out.push(')');
                self.after(out, to);
            }
            _ => {}
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn written(types: &Types, texts: &Texts, ty: Ty) -> [String; 2] {
        let kinds = Kinds { types, texts };
        let (mut spelled, mut declared) = (String::new(), String::new());
        kinds.spell(&mut spelled, ty);
        kinds.declare(&mut declared, ty, |out| out.push('t'));
        [spelled, declared]
    }

    #[test]
    fn a_declaration_is_read_from_its_name_outwards() {
        let (mut types, texts) = (Types::default(), Texts::default());
        let word = Ty::unsigned(32);
        let handler = types.function(word, &[word]);
        let handler = types.pointer(handler);
        let table = types.add(Type::Array(handler, 3));
        let bytes = types.pointer(Ty::BYTE);
        let lists = types.pointer(bytes);
        let nothing = types.function(Ty::VOID, &[]);
        let declared = |ty| written(&types, &texts, ty)[1].clone();
        assert_eq!(declared(table), "uint32_t (*t[3])(uint32_t)");
        assert_eq!(declared(lists), "uint8_t **t");
        assert_eq!(declared(nothing), "void t(void)");
        assert_eq!(declared(Ty::INT), "int t");
    }

    #[test]
    fn a_type_is_spelled_as_c_names_it() {
        let (mut types, mut texts) = (Types::default(), Texts::default());
        let word = Ty::unsigned(32);
        let handler = types.function(word, &[word]);
        let handler = types.pointer(handler);
        let node = types.add(Type::Struct(texts.add("node")));
        let spelled = |ty| written(&types, &texts, ty)[0].clone();
        assert_eq!(spelled(handler), "uint32_t (*)(uint32_t)");
        assert_eq!(spelled(node), "struct node");
        assert_eq!(spelled(Ty::int(24, true)), "int32_t");
        assert_eq!(spelled(Ty::BOOL), "bool");
        assert_eq!(spelled(Ty::real(80)), "long double");
    }
}
