//! What the steps of decompiling ask of the program around a function.

use std::fmt::Write;

use ouro_core::Opcode;
use ouro_core::number::Number;
use ouro_ir::{Called, Callee, Calls, Count, Gives, Name, Place, Program, REAL, Runs, Second};
use ouro_ir::{Signature, Stop, Userop};
use ouro_library::printf::{self, Reads};
use ouro_library::scanf;
use ouro_print::Names;
use ouro_program::Format;
use ouro_sleigh::pcode::{PcodeOp, Varnode};
use ouro_tree::{Around, Prototype, Widths};

use crate::body::Body;
use crate::code::Code;
use crate::ground::{Ground, Job};
use crate::known::Surveyed;
use crate::library::Header;

/// The instructions of a function, as the lifter asks for them.
pub(crate) struct Decoded<'a> {
    pub job: Job<'a>,
    pub body: &'a Body,
    /// The place of the instruction that is asked for next, most likely.
    pub next: usize,
}

impl Program for Decoded<'_> {
    fn pcode(&mut self, _span: usize, address: u64, ops: &mut Vec<PcodeOp>) -> Result<u32, Stop> {
        let rows = &self.body.rows;
        if rows.get(self.next).is_none_or(|row| row.address != address) {
            let missing = Stop::NotRepeated("an address has no instruction");
            self.next = self.body.index_of(address).ok_or(missing)?;
        }
        let row = &rows[self.next];
        self.next += 1;
        ops.clear();
        ops.extend_from_slice(self.body.ops_of(row));
        Ok(row.length)
    }

    fn callee(&mut self, target: u64) -> Result<Callee, Stop> {
        Ok(Callee::Function(target))
    }

    fn no_return(&mut self, address: u64, _direct: Option<u64>) -> Result<bool, Stop> {
        // The walk over the function found that out and stopped there.
        let index = self.body.index_of(address);
        Ok(index.is_some_and(|index| !self.body.rows[index].falls))
    }

    fn jumps(&mut self, address: u64) -> Result<Vec<u64>, Stop> {
        Ok(self.job.jumps.get(&address).cloned().unwrap_or_default())
    }

    fn userop(&mut self, address: u64, index: u64, _has_output: bool) -> Result<Userop, Stop> {
        let kernel = self.job.ground.target.kernel.as_ref();
        if let Some(kernel) = kernel.filter(|kernel| kernel.is_entered_by(index)) {
            return Ok(kernel.service(self.number_at(address, index, kernel.number())));
        }
        let unknown = Stop::NotRepeated("an operation has a number the language has no name for");
        let name = self.job.ground.target.userops.get(index as usize);
        Ok(Userop::Named(name.ok_or(unknown)?.clone()))
    }
}

impl Decoded<'_> {
    /// The number that a register holds, if that is known, before the
    /// operation of a number that only the language knows.
    fn number_at(&self, address: u64, operation: u64, register: Varnode) -> Option<Number> {
        let row = self.body.index_of(address)?;
        let mut ops = self.body.ops_of(&self.body.rows[row]).iter();
        let is_it = |op: &PcodeOp| {
            op.opcode == Opcode::CallOther
                && op.inputs.first().is_some_and(|by| by.offset == operation)
        };
        let index = ops.position(is_it)?;
        Code::new(self.job, self.body).number((row, index), register)
    }
}

/// What the steps after lifting ask about the other functions.
pub(crate) struct Others<'a> {
    /// The function that asks.
    pub job: Job<'a>,
    pub body: &'a Body,
    pub known: &'a Surveyed<'a>,
}

impl Others<'_> {
    fn found(&self, address: u64) -> Option<&Signature> {
        self.job.ground.functions.found(address)?.signature.as_ref()
    }

    /// What is known of one of the program's own functions that nobody knows
    /// anything of yet. Its name may be that of a function of a library.
    fn by_its_name(&self, address: u64) -> Called {
        let called = self.job.ground.program.name_at(address);
        let called = called.map_or(UNKNOWN, |name| Header::of(name).called);
        Called {
            name: None,
            ..called
        }
    }
}

/// A callee nothing is known of.
const UNKNOWN: Called = Called {
    name: None,
    count: Count::AsSet,
    reals: Vec::new(),
    real_result: None,
    gives: Gives::Unknown,
};

impl Calls for Others<'_> {
    fn at(&mut self, target: u64) -> Result<Called, Stop> {
        if let Some(header) = self.job.ground.header(target) {
            return Ok(header.called.clone());
        }
        let Some(signature) = self.found(target) else {
            return Ok(self.by_its_name(target));
        };
        let gives = match signature.second {
            Second::Unsaid if !signature.returns => Gives::Nothing,
            Second::Unsaid => Gives::Unknown,
            Second::Pair => Gives::Pair,
            Second::Kept => Gives::Kept,
        };
        Ok(Called {
            name: None,
            count: Count::Exactly(signature.params),
            reals: signature.reals.clone(),
            real_result: signature.real_result,
            gives,
        })
    }

    fn through(&mut self, slot: u64) -> Result<Called, Stop> {
        let header = self.job.ground.imported(slot);
        Ok(header.map_or(UNKNOWN, |header| header.called.clone()))
    }

    fn nobody(&mut self) -> Result<Called, Stop> {
        Ok(UNKNOWN)
    }

    fn overwrites(&mut self, target: u64) -> Result<Option<Runs>, Stop> {
        let found = self.job.ground.functions.found(target);
        Ok(found.and_then(|found| found.overwrites.clone()))
    }

    fn conversions(&mut self, address: u64) -> Result<Option<u32>, Stop> {
        let Some(text) = self.job.ground.format_at(address) else {
            return Ok(None);
        };
        let Widths { address, long } = self.job.ground.widths();
        let widths = printf::Widths { address, long };
        let written = printf::arguments(text, widths).map(|asked| asked.len());
        let read = scanf::kept(text);
        // A `*` asks for one more value to write, and for none to read. Whose
        // format this is nobody says here.
        let is_told = written.is_none() || read.is_none() || written == read;
        let count = written.or(read).filter(|_| is_told);
        Ok(count.map(|count| count as u32))
    }

    fn takes(
        &mut self,
        name: &Name,
        address: u64,
        word: u32,
        windows: bool,
    ) -> Result<Option<Vec<u32>>, Stop> {
        let Some(text) = self.job.ground.format_at(address) else {
            return Ok(None);
        };
        let address = 8 * word;
        if name.ends_with("scanf") {
            return Ok(scanf::kept(text).map(|count| vec![address; count]));
        }
        let long = if windows { 32 } else { address };
        let asked = printf::arguments(text, printf::Widths { address, long });
        Ok(asked.map(|asked| asked.into_iter().map(bits_of).collect()))
    }

    fn depth(&mut self) -> Result<i64, Stop> {
        let pointer = self.job.ground.target.conventions.pointer;
        Ok(self.body.depth(pointer))
    }

    fn gives_pair(&mut self) -> Result<bool, Stop> {
        Ok(self.known.is_pair_read(self.job.entry))
    }
}

/// How the lifter is told what an argument of `printf` is read as.
const fn bits_of(read: Reads) -> u32 {
    match read {
        Reads::Whole(bits) => bits,
        Reads::Real => REAL,
    }
}

impl Around for Ground<'_> {
    fn is_function(&self, address: u64) -> bool {
        self.functions.is_start(address)
    }

    fn register(&self, place: Place) -> Option<&str> {
        self.target.registers.get(&place).map(String::as_str)
    }

    fn called(&self, address: u64) -> ouro_tree::Called {
        let found = self.functions.found(address);
        let signature = found.and_then(|found| found.signature.as_ref());
        ouro_tree::Called {
            gives_signed: signature.is_some_and(|signature| signature.gives_signed),
            pure: false,
        }
    }

    fn forks(&self, _name: &str) -> bool {
        false
    }

    /// A stub goes by the name of what it hands on to.
    fn library(&self, address: u64) -> Option<&str> {
        self.header(address)?.called.name.as_deref()
    }

    fn prototype(&self, address: u64) -> Option<&Prototype> {
        self.functions.found(address)?.prototype.as_ref()
    }

    fn widths(&self) -> Widths {
        let address = 8 * self.target.machine.pointer_size;
        let long = match self.program.format() {
            Format::Elf | Format::MachO => address,
            Format::Pe => 32,
        };
        Widths { address, long }
    }
}

impl Ground<'_> {
    /// Write a name as the languages of C's family can have it.
    fn name(&self, kind: &str, address: u64, out: &mut String) {
        let Some(name) = self.program.name_at(address) else {
            let _ = write!(out, "{kind}_{address:08x}");
            return;
        };
        let is_plain = |letter: char| letter == '_' || letter.is_ascii_alphanumeric();
        if name.starts_with(|letter: char| letter.is_ascii_digit()) {
            out.push('_');
        }
        out.extend(
            name.chars()
                .map(|letter| if is_plain(letter) { letter } else { '_' }),
        );
    }
}

impl Names for Ground<'_> {
    fn function(&self, address: u64, out: &mut String) {
        self.name("FUN", address, out);
    }

    fn global(&self, address: u64, out: &mut String) {
        self.name("DAT", address, out);
    }
}
