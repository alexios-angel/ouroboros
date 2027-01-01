//! The names in an ELF file, and which of them are functions.

use object::Endianness;
use object::elf;
use object::read::StringTable;
use object::read::elf::{FileHeader, SectionHeader, Sym, SymbolTable};

use super::Reader;
use crate::fill::{names_of, text};
use crate::{Sources, Start, Unreadable};

/// Whether a symbol is a mark of the assembler for ARM, as `$x` and `$d.1`. It
/// tells what kind of bytes follow.
pub(super) fn is_mark(name: &[u8]) -> bool {
    let kind = name.split(|byte| *byte == b'.').next();
    matches!(kind, Some(b"$a" | b"$d" | b"$t" | b"$x"))
}

/// Whether a symbol names the part of a function that its compiler moved away,
/// as gcc's `main.cold` and clang's `main.cold.1`.
pub(super) fn is_cold(name: &[u8]) -> bool {
    let Some(at) = name.windows(5).rposition(|piece| piece == b".cold") else {
        return false;
    };
    let number = &name[at + 5..];
    number.iter().all(|c| *c == b'.' || c.is_ascii_digit())
}

/// A table of symbols, and what they are called.
pub(super) struct Symbols<'data, Elf: FileHeader> {
    pub table: SymbolTable<'data, Elf>,
    names: StringTable<'data>,
}

impl<'data, Elf: FileHeader> Symbols<'data, Elf> {
    /// The name of a symbol. One that is broken is empty.
    pub fn name(&self, endian: Elf::Endian, symbol: &Elf::Sym) -> &'data [u8] {
        symbol.name(endian, self.names).unwrap_or_default()
    }
}

/// The name of what the function at an address chooses when the program starts.
pub(super) struct Choice<'data> {
    pub chooser: u64,
    pub name: &'data str,
    is_weak: bool,
}

impl<'data, Elf: FileHeader<Endian = Endianness>> Reader<'data, Elf> {
    /// Read the names, and give the tables they stand in, in the order of the
    /// file.
    pub(super) fn symbols(&mut self) -> Result<Vec<Symbols<'data, Elf>>, Unreadable> {
        let mut tables = Vec::new();
        for (index, section) in self.sections.enumerate() {
            let table = section.symbols(self.endian, self.data, &self.sections, index)?;
            if let Some(table) = table {
                self.table(section)?;
                tables.push(self.with_names(table)?);
            }
        }
        for symbols in &tables {
            self.exports(&symbols.table);
        }
        let symbols = tables
            .iter()
            .flat_map(|t| t.table.iter().map(move |s| (t, s)));
        for (table, symbol) in symbols {
            let name = self.unread.name(table.name(self.endian, symbol))?;
            if !name.is_empty() && !is_mark(name) && self.is_place(symbol) {
                self.symbol(symbol, name);
            }
        }
        self.origins(&tables);
        self.settle_choices();
        Ok(tables)
    }

    /// A table of symbols with its names. Several tables can have the same
    /// names, and to find what belongs to one took a look at all sections.
    fn with_names(
        &mut self,
        table: SymbolTable<'data, Elf>,
    ) -> Result<Symbols<'data, Elf>, Unreadable> {
        let names = self.sections.section(table.string_section());
        let names = names.and_then(|names| names.data(self.endian, self.data));
        let names = names.unwrap_or_default();
        self.unread.share(names.len() + self.sections.len())?;
        Ok(Symbols {
            table,
            names: names_of(names),
        })
    }

    /// Keep one name of each choice: rather `strstr` than `__libc_strstr`, which
    /// the library keeps for itself, rather `strchr` than its weak old name
    /// `index`, and rather `sin` than `sinf64`.
    fn settle_choices(&mut self) {
        let key = |choice: &Choice<'_>| {
            let is_inner = choice.name.starts_with('_');
            let length = choice.name.len();
            (choice.chooser, is_inner, choice.is_weak, length)
        };
        self.choices.sort_by_key(key);
        self.choices.dedup_by_key(|choice| choice.chooser);
        for Choice { chooser, name, .. } in &self.choices {
            // The GNU library calls its own functions that choose so.
            self.program.add_name(*chooser, format!("{name}_ifunc"));
        }
    }

    /// Note which functions of a table other programs may ask for by their
    /// names. There is only one that the loader looks at.
    fn exports(&mut self, table: &SymbolTable<'data, Elf>) {
        let section = self.sections.section(table.section());
        if !section.is_ok_and(|section| section.sh_type(self.endian) == elf::SHT_DYNSYM) {
            return;
        }
        for symbol in table.iter() {
            let is_seen = [elf::STV_DEFAULT, elf::STV_PROTECTED].contains(&symbol.st_visibility());
            let is_given = is_seen && symbol.st_bind() != elf::STB_LOCAL;
            if is_given && symbol.st_type() == elf::STT_FUNC && self.is_place(symbol) {
                let address = self.at(symbol.st_value(self.endian).into());
                let start = Start::at(address, Sources::EXPORT);
                self.program.starts.push(start);
            }
        }
    }

    /// Whether the value of a symbol is an address of the program.
    pub(super) fn is_place(&self, symbol: &Elf::Sym) -> bool {
        // The value of a thread's own variable is none.
        let others = [elf::STT_SECTION, elf::STT_FILE, elf::STT_TLS];
        symbol.st_shndx(self.endian).index().is_some() && !others.contains(&symbol.st_type())
    }

    fn symbol(&mut self, symbol: &Elf::Sym, name: &'data [u8]) {
        let address = self.at(symbol.st_value(self.endian).into());
        let size: u64 = symbol.st_size(self.endian).into();
        let start = |said_by| Start {
            end: (size > 0).then(|| address.wrapping_add(size)),
            ..Start::at(address, said_by)
        };
        if symbol.st_type() == elf::STT_GNU_IFUNC {
            self.choices.push(Choice {
                chooser: address,
                name: text(name),
                is_weak: symbol.st_bind() == elf::STB_WEAK,
            });
            self.program.starts.push(start(Sources::STARTER));
            return;
        }
        self.program.add_name(address, text(name));
        if symbol.st_type() != elf::STT_FUNC {
            self.program
                .sizes
                .extend((size > 0).then_some((address, size)));
            return;
        }
        let said_by = if is_cold(name) {
            Sources::PART
        } else {
            Sources::SYMBOL
        };
        self.program.starts.push(start(said_by));
    }
}
