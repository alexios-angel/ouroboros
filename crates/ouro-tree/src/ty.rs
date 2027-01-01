//! The types of what a tree works out and of what its variables hold.

use rustc_hash::FxHashMap;
use serde::{Deserialize, Serialize};

use crate::text::Text;

/// A type.
///
/// Nearly every type is a number, so those are told by the value itself: how
/// many bits, and in the lowest two whether it is signed. Any other is told by
/// its place in [`Types`].
#[derive(Clone, Copy, PartialEq, Eq, Hash, PartialOrd, Ord, Debug, Serialize, Deserialize)]
pub struct Ty(u32);

const LISTED: u32 = 0;
const UNSIGNED: u32 = 1;
const SIGNED: u32 = 2;
const REAL: u32 = 3;

impl Ty {
    /// Nothing: what a function without a result gives.
    pub const VOID: Self = Self(REAL);
    /// A truth, 0 or 1: what a comparison, `!`, `&&` and `||` give.
    pub const BOOL: Self = Self::int(1, false);
    /// A byte.
    pub const BYTE: Self = Self::int(8, false);
    /// The address of code of unknown shape, which C has no type for.
    pub const CODE: Self = Self(1 << 2);
    /// A signed number of 32 bits where the source is sure to say `int`.
    pub const INT: Self = Self(2 << 2);

    /// A whole number of so many bits.
    #[must_use]
    pub const fn int(bits: u32, signed: bool) -> Self {
        Self(bits << 2 | if signed { SIGNED } else { UNSIGNED })
    }

    /// A whole number without a sign.
    #[must_use]
    pub const fn unsigned(bits: u32) -> Self {
        Self::int(bits, false)
    }

    /// A floating-point number of so many bits.
    #[must_use]
    pub const fn real(bits: u32) -> Self {
        Self(bits << 2 | REAL)
    }

    /// Whether the value itself tells it: it is a number, or nothing.
    pub(crate) const fn is_plain(self) -> bool {
        self.0 & 3 != LISTED
    }

    /// How many bits a whole number has, and whether it is signed. None for
    /// what is none, or is one under a name of its own.
    #[must_use]
    pub const fn whole(self) -> Option<(u32, bool)> {
        match self.0 & 3 {
            UNSIGNED => Some((self.0 >> 2, false)),
            SIGNED => Some((self.0 >> 2, true)),
            _ => None,
        }
    }

    /// How many bits a floating-point number has.
    #[must_use]
    pub const fn real_bits(self) -> Option<u32> {
        match self.0 & 3 {
            REAL if self.0 >> 2 != 0 => Some(self.0 >> 2),
            _ => None,
        }
    }

    /// How many bits a number has, whole or not.
    #[must_use]
    pub const fn bits(self) -> Option<u32> {
        match self.0 & 3 {
            LISTED => None,
            _ if self.0 >> 2 == 0 => None,
            _ => Some(self.0 >> 2),
        }
    }

    /// How many bytes a number has, where it has whole ones.
    #[must_use]
    pub const fn bytes(self) -> Option<u32> {
        match self.bits() {
            Some(bits) if bits % 8 == 0 => Some(bits / 8),
            _ => None,
        }
    }
}

/// What a type is.
#[derive(Clone, Copy, PartialEq, Eq, Hash, Debug, Serialize, Deserialize)]
pub enum Type {
    /// Nothing.
    Void,
    /// A whole number of `bits` bits, signed or not. One bit is a truth.
    Int {
        /// How many bits it has.
        bits: u32,
        /// Whether its highest bit is a sign.
        signed: bool,
    },
    /// A floating-point number of so many bits.
    Real(u32),
    /// The address of what has another type.
    Pointer(Ty),
    /// So many of one type, one after another.
    Array(Ty, u64),
    /// A function: what it gives, and the types of what it takes, by their
    /// place among the [`Types::lists`].
    Function(Ty, TyList),
    /// A structure, by its name. What its fields are is the program's to say.
    Struct(Text),
    /// A type written by a name of its own, and the type that name stands for.
    Named(Text, Ty),
}

/// Some types, by their place in [`Types::list`].
#[derive(Clone, Copy, PartialEq, Eq, Hash, Debug, Serialize, Deserialize)]
pub struct TyList(u32);

/// The types of a tree that are no plain numbers, each kept once.
#[derive(Clone, Debug, Serialize, Deserialize)]
#[serde(from = "Listed", into = "Listed")]
pub struct Types {
    listed: Vec<Type>,
    known: FxHashMap<Type, Ty>,
    lists: Vec<Vec<Ty>>,
}

/// What is written down of [`Types`]: the rest follows from it.
#[derive(Serialize, Deserialize)]
struct Listed {
    listed: Vec<Type>,
    lists: Vec<Vec<Ty>>,
}

impl From<Types> for Listed {
    fn from(Types { listed, lists, .. }: Types) -> Self {
        Self { listed, lists }
    }
}

impl From<Listed> for Types {
    fn from(Listed { listed, lists }: Listed) -> Self {
        let each = listed.iter().enumerate();
        let known = each.map(|(at, held)| (*held, Ty((at as u32) << 2)));
        Self {
            known: known.collect(),
            listed,
            lists,
        }
    }
}

impl Default for Types {
    fn default() -> Self {
        let mut made = Self {
            listed: Vec::new(),
            known: FxHashMap::default(),
            lists: Vec::new(),
        };
        made.clear();
        made
    }
}

impl Types {
    /// Forget every type but those that always are there.
    pub fn clear(&mut self) {
        self.listed.clear();
        self.known.clear();
        self.lists.clear();
        let code = self.add(Type::Named(Text::CODE, Ty::VOID));
        // The two that `Ty` has constants for, at the places these name.
        self.add(Type::Pointer(code));
        self.add(Type::Named(Text::INT, Ty::int(32, true)));
    }

    /// The type that is this.
    pub fn add(&mut self, held: Type) -> Ty {
        match held {
            Type::Void => return Ty::VOID,
            Type::Int { bits, signed } => return Ty::int(bits, signed),
            Type::Real(bits) => return Ty::real(bits),
            _ => {}
        }
        let next = Ty((self.listed.len() as u32) << 2);
        let found = *self.known.entry(held).or_insert(next);
        if found == next {
            self.listed.push(held);
        }
        found
    }

    /// What a type is.
    #[must_use]
    #[inline]
    pub fn get(&self, ty: Ty) -> Type {
        let above = ty.0 >> 2;
        match ty.0 & 3 {
            LISTED => self.listed[above as usize],
            REAL if above == 0 => Type::Void,
            REAL => Type::Real(above),
            sign => Type::Int {
                bits: above,
                signed: sign == SIGNED,
            },
        }
    }

    /// The address of what has type `to`.
    pub fn pointer(&mut self, to: Ty) -> Ty {
        self.add(Type::Pointer(to))
    }

    /// A function that takes and gives these.
    pub fn function(&mut self, gives: Ty, takes: &[Ty]) -> Ty {
        let known = self.lists.iter().position(|list| list == takes);
        let at = known.unwrap_or_else(|| {
            self.lists.push(takes.to_vec());
            self.lists.len() - 1
        });
        self.add(Type::Function(gives, TyList(at as u32)))
    }

    /// The types of a list.
    #[must_use]
    pub fn list(&self, list: TyList) -> &[Ty] {
        &self.lists[list.0 as usize]
    }

    /// What a type is without the names above it: `int` is a signed number of
    /// 32 bits.
    #[must_use]
    #[inline]
    pub fn bare(&self, mut ty: Ty) -> Ty {
        while ty.0 & 3 == LISTED
            && let Type::Named(_, under) = self.listed[(ty.0 >> 2) as usize]
        {
            ty = under;
        }
        ty
    }

    /// The names among the types: those of structures, and those that stand for
    /// another type. Each is there once for each type it is a part of.
    pub fn names(&self) -> impl Iterator<Item = Text> {
        self.listed.iter().filter_map(|held| match held {
            Type::Struct(name) | Type::Named(name, _) => Some(*name),
            _ => None,
        })
    }

    /// The names that C writes a type with.
    #[must_use]
    pub fn names_in(&self, ty: Ty) -> Vec<Text> {
        match self.get(ty) {
            Type::Pointer(of) | Type::Array(of, _) => self.names_in(of),
            Type::Function(gives, takes) => {
                let all = self.list(takes).iter().chain([&gives]);
                all.flat_map(|ty| self.names_in(*ty)).collect()
            }
            Type::Struct(name) | Type::Named(name, _) => vec![name],
            Type::Void | Type::Int { .. } | Type::Real(_) => Vec::new(),
        }
    }

    /// What an address of this type is the address of. None for what is no
    /// address.
    #[must_use]
    #[inline]
    pub fn pointee(&self, ty: Ty) -> Option<Ty> {
        match self.get(self.bare(ty)) {
            Type::Pointer(to) => Some(to),
            _ => None,
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::text::Texts;

    #[test]
    fn a_number_needs_no_list() {
        assert_eq!(Ty::int(32, true).whole(), Some((32, true)));
        assert_eq!(Ty::unsigned(512).whole(), Some((512, false)));
        assert_eq!(Ty::real(64).real_bits(), Some(64));
        assert_eq!((Ty::VOID.whole(), Ty::VOID.real_bits()), (None, None));
        assert_eq!((Ty::VOID.bits(), Ty::real(32).bits()), (None, Some(32)));
        let types = Types::default();
        assert_eq!(types.get(Ty::VOID), Type::Void);
        assert_eq!(types.get(Ty::real(32)), Type::Real(32));
        let truth = Type::Int {
            bits: 1,
            signed: false,
        };
        assert_eq!(types.get(Ty::BOOL), truth);
    }

    #[test]
    fn a_type_is_kept_once() {
        let mut types = Types::default();
        let bytes = types.pointer(Ty::BYTE);
        assert_eq!(types.pointer(Ty::BYTE), bytes);
        assert_eq!(types.pointee(bytes), Some(Ty::BYTE));
        assert_eq!(
            types.add(Type::Int {
                bits: 8,
                signed: false
            }),
            Ty::BYTE
        );
        let one = types.function(Ty::VOID, &[bytes, Ty::BYTE]);
        assert_eq!(types.function(Ty::VOID, &[bytes, Ty::BYTE]), one);
        assert_ne!(types.function(Ty::VOID, &[bytes]), one);
        types.clear();
        assert_ne!(types.pointer(Ty::unsigned(16)), types.pointer(Ty::BYTE));
    }

    #[test]
    fn a_name_is_told_wherever_its_type_is() {
        let (mut types, mut texts) = (Types::default(), Texts::default());
        let [file, size] = ["FILE", "size_t"].map(|name| texts.add(name));
        let given = types.add(Type::Struct(file));
        let given = types.pointer(given);
        types.pointer(given);
        types.add(Type::Named(size, Ty::unsigned(64)));
        let mut names: Vec<&str> = types.names().map(|name| texts.get(name)).collect();
        names.sort_unstable();
        assert_eq!(names, ["FILE", "code", "int", "size_t"]);
    }

    #[test]
    fn a_type_is_written_with_the_names_of_all_it_is_made_of() {
        let (mut types, mut texts) = (Types::default(), Texts::default());
        let [file, size] = ["FILE", "size_t"].map(|name| texts.add(name));
        let file = types.add(Type::Struct(file));
        let file = types.pointer(file);
        let files = types.add(Type::Array(file, 2));
        let size = types.add(Type::Named(size, Ty::unsigned(64)));
        let called = types.function(Ty::INT, &[files, size, Ty::BYTE]);
        let names = types.names_in(called).into_iter();
        let names: Vec<&str> = names.map(|name| texts.get(name)).collect();
        assert_eq!(names, ["FILE", "size_t", "int"]);
    }

    #[test]
    fn the_named_types_are_where_their_constants_say() {
        let types = Types::default();
        assert_eq!(
            types.get(Ty::INT),
            Type::Named(Text::INT, Ty::int(32, true))
        );
        assert_eq!(types.bare(Ty::INT), Ty::int(32, true));
        let code = types.pointee(Ty::CODE).unwrap();
        assert_eq!(types.get(code), Type::Named(Text::CODE, Ty::VOID));
        assert_eq!(types.pointee(Ty::INT), None);
    }
}
