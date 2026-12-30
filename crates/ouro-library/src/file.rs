//! The file of one library, as `tools/abi/harvest.py` writes it from the
//! library's headers.

use std::collections::BTreeMap;

use rustc_hash::FxHashMap;
use serde::{Deserialize, Serialize};

pub type Table<'a, T> = FxHashMap<&'a str, T>;

/// What the file says of a library. It has more in it that is not read here.
///
/// JSON has a table `F` of its functions, by their names. The form that
/// `build.rs` writes has the same bytes for a table as for a list of pairs,
/// and a list is read much faster.
#[derive(Serialize, Deserialize)]
pub struct Library<'a, F = Vec<(&'a str, Declared<'a>)>> {
    #[serde(rename = "library")]
    pub name: &'a str,
    /// What to include for a function that names no header of its own.
    #[serde(borrow)]
    pub headers: Vec<&'a str>,
    pub functions: F,
    #[serde(borrow, default)]
    pub variables: Table<'a, Variable<'a>>,
    #[serde(borrow)]
    pub constants: Table<'a, Constants<'a>>,
    /// Which of the constants a parameter takes: by its type,
    #[serde(borrow, rename = "types")]
    pub taken_by_type: Table<'a, &'a str>,
    /// or by its name.
    #[serde(borrow, rename = "parameters")]
    pub taken_by_name: Table<'a, &'a str>,
    /// What the machine takes a value of a type for.
    #[serde(borrow, default)]
    pub kinds: Table<'a, &'a str>,
}

/// What the file says of a function.
#[derive(Serialize, Deserialize)]
pub struct Declared<'a> {
    pub returns: &'a str,
    /// The type and the name of each. The name is empty where the header gives
    /// none.
    #[serde(borrow)]
    pub parameters: Vec<(&'a str, &'a str)>,
    pub variadic: bool,
    pub header: Option<&'a str>,
    #[serde(default)]
    pub needs: &'a str,
    /// Other names by which its callers may call it.
    #[serde(borrow, default)]
    pub symbols: Vec<&'a str>,
}

/// A variable that a library has for programs to read.
#[derive(Serialize, Deserialize, Debug)]
pub struct Variable<'a> {
    /// Its type, with the brackets of an array after it.
    #[serde(rename = "type")]
    pub ty: &'a str,
    /// What to include for it.
    pub header: &'a str,
    /// What a compiler has to be told for that header to declare it, as
    /// `Function::needs`.
    #[serde(default)]
    pub needs: &'a str,
}

/// Named constants that one kind of parameter takes.
#[derive(Serialize, Deserialize, Debug)]
pub struct Constants<'a> {
    #[serde(borrow)]
    pub(crate) values: BTreeMap<i64, &'a str>,
    /// Whether each is a bit, and a value several of them joined with `|`.
    pub(crate) bits: bool,
}
