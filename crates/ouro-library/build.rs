//! Writes what the libraries' files say in a form that is read much faster
//! than JSON, for `src/headers.rs` to hold.

use std::collections::BTreeMap;
use std::error::Error;
use std::path::{Path, PathBuf};
use std::{env, fs};

#[path = "src/file.rs"]
mod file;

use file::{Declared, Library};

const FILES: &str = "../../src/ouroboros/abi/libraries";

fn main() -> Result<(), Box<dyn Error>> {
    println!("cargo::rerun-if-changed={FILES}");
    let mut paths = Vec::<PathBuf>::new();
    for entry in fs::read_dir(FILES)? {
        paths.push(entry?.path());
    }
    paths.retain(|path| path.extension().is_some_and(|ending| ending == "json"));
    paths.sort();
    let texts: Vec<_> = paths
        .iter()
        .map(fs::read_to_string)
        .collect::<Result<_, _>>()?;
    let read = |text| serde_json::from_str::<Library<BTreeMap<&str, Declared>>>(text);
    let libraries: Vec<_> = texts
        .iter()
        .map(|text| read(text))
        .collect::<Result<_, _>>()?;
    let out = env::var_os("OUT_DIR").ok_or("cargo names a folder")?;
    fs::write(
        Path::new(&out).join("libraries"),
        postcard::to_allocvec(&libraries)?,
    )?;
    Ok(())
}
