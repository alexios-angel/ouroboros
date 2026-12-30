//! Decompiles a program from the command line, without the Python.

use std::collections::BTreeMap;
use std::fs;
use std::path::{Path, PathBuf};
use std::sync::Mutex;
use std::sync::atomic::{AtomicU64, Ordering};
use std::time::Instant;

use clap::Parser;
use ouro_engine::{Made, Refused, Report, Target, Whole};
use ouro_program::Program;

/// How many functions go into one file.
const TOGETHER: usize = 128;

/// Decompile a whole program into a folder of C files.
#[derive(Parser)]
struct Arguments {
    /// The program.
    program: PathBuf,
    /// The folder that says what the processor is: `image` and `target.json`.
    #[arg(long)]
    target: PathBuf,
    /// The folder to write the C to: source files with their headers. Without
    /// it nothing is written.
    #[arg(long)]
    out: Option<PathBuf>,
    /// Write no source files, but some functions into each file, in the order
    /// of their addresses and with nothing before them.
    #[arg(long, requires = "out")]
    functions: bool,
    /// Only the function that starts here, and those it calls. May be given
    /// more than once.
    #[arg(long, value_parser = address)]
    only: Vec<u64>,
    /// How many threads to use: with 0, as many as the processor has.
    #[arg(long, default_value_t = 0)]
    threads: usize,
}

type Failure = Box<dyn std::error::Error>;

fn main() -> Result<(), Failure> {
    let arguments = Arguments::parse();
    let began = Instant::now();
    let bytes = fs::read(&arguments.program)?;
    let program = Program::read(&bytes)?;
    let target = target_in(&arguments.target)?;
    let reading = began.elapsed();
    let whole = Whole {
        program: &program,
        target: &target,
        only: &arguments.only,
        threads: arguments.threads,
    };
    let report = write(&whole, &arguments)?;
    println!(
        "read in {reading:.2?}, {report}, all in {:.2?}",
        began.elapsed()
    );
    Ok(())
}

/// Decompile a program, and write its C in the way that is wanted.
fn write(whole: &Whole<'_>, arguments: &Arguments) -> Result<Report, Failure> {
    let parts = arguments.out.clone().filter(|_| arguments.functions);
    let output = Output::new(parts)?;
    let take = |made: Made<'_>| output.take(&made);
    let report = match &arguments.out {
        Some(folder) if !arguments.functions => {
            let (report, written) = whole.write_project(folder, &take)?;
            println!("{written}");
            report
        }
        _ => whole.decompile(&take)?,
    };
    output.finish();
    Ok(report)
}

/// An address: a hexadecimal number, with or without `0x`.
fn address(text: &str) -> Result<u64, std::num::ParseIntError> {
    u64::from_str_radix(text.trim_start_matches("0x"), 16)
}

/// The processor that a folder tells of.
fn target_in(folder: &Path) -> Result<Target, Failure> {
    let image = fs::read(folder.join("image"))?;
    Ok(Target::read(
        &image,
        &fs::read(folder.join("target.json"))?,
    )?)
}

/// Where the C goes, and why some functions have none.
struct Output {
    folder: Option<PathBuf>,
    /// The files that are not finished: the C of each function they have so
    /// far, by its number.
    files: Mutex<BTreeMap<usize, BTreeMap<usize, String>>>,
    /// How many functions there are no C for, by the reason.
    refused: Mutex<BTreeMap<String, usize>>,
    letters: AtomicU64,
}

impl Output {
    fn new(folder: Option<PathBuf>) -> std::io::Result<Self> {
        if let Some(folder) = &folder {
            fs::create_dir_all(folder)?;
        }
        Ok(Self {
            folder,
            files: Mutex::default(),
            refused: Mutex::default(),
            letters: AtomicU64::new(0),
        })
    }

    fn take(&self, made: &Made<'_>) {
        let text = match &made.text {
            Ok(text) => (*text).to_owned(),
            Err(refused) => self.excuse(made.entry, refused),
        };
        self.letters.fetch_add(text.len() as u64, Ordering::Relaxed);
        if self.folder.is_some() {
            self.put(made.index, text);
        }
    }

    /// What stands in place of the C of a function that has none.
    fn excuse(&self, entry: u64, refused: &Refused) -> String {
        let why = refused.to_string();
        let text = refused.instead_of(entry);
        *self.refused.lock().unwrap().entry(why).or_default() += 1;
        text
    }

    /// Put the text of a function into its file, and write that once it has
    /// all of its functions.
    fn put(&self, index: usize, text: String) {
        let number = index / TOGETHER;
        let mut files = self.files.lock().unwrap();
        let file = files.entry(number).or_default();
        file.insert(index, text);
        if file.len() == TOGETHER {
            let file = files.remove(&number).unwrap_or_default();
            drop(files);
            self.write(number, &file);
        }
    }

    fn write(&self, number: usize, file: &BTreeMap<usize, String>) {
        let Some(folder) = &self.folder else { return };
        let text: String = file.values().map(String::as_str).collect();
        fs::write(folder.join(format!("part_{number:05}.c")), text).expect("the C can be written");
    }

    /// Write what is left, and say how it went.
    fn finish(&self) {
        for (number, file) in std::mem::take(&mut *self.files.lock().unwrap()) {
            self.write(number, &file);
        }
        println!("{} letters of C", self.letters.load(Ordering::Relaxed));
        for (why, count) in &*self.refused.lock().unwrap() {
            println!("{count} have no C: {why}");
        }
    }
}
