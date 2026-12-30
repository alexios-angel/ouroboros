//! What is known of the program around a function, as the Python wrote it down.

use std::collections::BTreeMap;

use ouro_ir::Place;
use ouro_print::{Language, Names, fitting};
use ouro_tree::Called;

/// What is known of the program around a function.
#[derive(serde::Deserialize)]
pub struct Around {
    names: BTreeMap<u64, String>,
    /// Its functions that only hand on to one of a library.
    library: Vec<u64>,
}

impl Around {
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

/// The first four are for raising alone.
impl ouro_tree::Around for Around {
    fn is_function(&self, _: u64) -> bool {
        false
    }

    fn register(&self, _: Place) -> Option<&str> {
        None
    }

    fn called(&self, _: u64) -> Called {
        Called::default()
    }

    fn forks(&self, _: &str) -> bool {
        false
    }

    fn library(&self, address: u64) -> Option<&str> {
        let known = self.library.contains(&address);
        known.then(|| &*self.names[&address])
    }
}
