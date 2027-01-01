//! What is known of the program around a function, as the Python wrote it down.

mod spelled;

use std::collections::{BTreeMap, BTreeSet};

use ouro_ir::Place;
use ouro_print::{Language, Names, fitting};
use ouro_tree::{Called, Prototype, Widths};
use serde::{Deserialize, Deserializer, de::Error as _};

/// What is known of the program around a function.
#[derive(serde::Deserialize)]
pub struct Around {
    names: BTreeMap<u64, String>,
    /// Its functions that only hand on to one of a library.
    library: BTreeSet<u64>,
    /// Its functions that never come back to what calls them.
    #[serde(default)]
    never_back: BTreeSet<u64>,
    /// What its own functions take and give.
    #[serde(default, deserialize_with = "prototypes")]
    prototypes: BTreeMap<u64, Prototype>,
    /// How many bytes an address has.
    word: u32,
    os: String,
    /// Where the function starts.
    #[serde(default)]
    pub entry: u64,
    #[serde(default)]
    pub is_cxx: bool,
}

fn prototypes<'de, D: Deserializer<'de>>(from: D) -> Result<BTreeMap<u64, Prototype>, D::Error> {
    let texts = BTreeMap::<u64, String>::deserialize(from)?;
    let all = texts.into_iter().map(|(address, text)| {
        let found = spelled::prototype(&text).ok_or_else(|| D::Error::custom(text))?;
        Ok((address, found))
    });
    all.collect()
}

impl Around {
    /// The language that the function is written in.
    pub fn language(&self) -> Language {
        if self.is_cxx {
            Language::Cxx
        } else {
            Language::C
        }
    }

    fn named(&self, address: u64, out: &mut String) {
        out.push_str(&fitting(&self.names[&address], Language::C));
    }
}

impl Names for Around {
    fn function(&self, address: u64, out: &mut String) {
        self.named(address, out);
    }

    fn global(&self, address: u64, out: &mut String) {
        self.named(address, out);
    }
}

/// The first four are for raising, but for what never comes back.
impl ouro_tree::Around for Around {
    fn is_function(&self, _: u64) -> bool {
        false
    }

    fn register(&self, _: Place) -> Option<&str> {
        None
    }

    fn called(&self, address: u64) -> Called {
        Called {
            never_returns: self.never_back.contains(&address),
            ..Called::default()
        }
    }

    fn forks(&self, _: &str) -> bool {
        false
    }

    fn library(&self, address: u64) -> Option<&str> {
        let known = self.library.contains(&address);
        known.then(|| &*self.names[&address])
    }

    fn prototype(&self, address: u64) -> Option<&Prototype> {
        self.prototypes.get(&address)
    }

    fn widths(&self) -> Widths {
        let address = 8 * self.word;
        let long = if self.os == "windows" { 32 } else { address };
        Widths { address, long }
    }
}
