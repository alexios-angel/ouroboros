//! A source file, and the header with what others use of it.

use std::collections::BTreeSet;
use std::fmt::Write as _;

use ouro_library::Function;
use ouro_print::Names;

use super::Kept;
use super::data::Data;
use super::mentions::Mentions;
use super::needs::{Headers, Needs, is_foreign};
use super::plan::{Placed, Plan};

/// What each header begins with.
pub(super) const START: &str = "#pragma once\n\n#include \"ouro.h\"\n";

/// The word before what is defined somewhere else.
const BORROWED: &str = "extern ";

/// Writes the files of a project.
pub(crate) struct Writer<'a> {
    pub data: &'a Data<'a>,
    pub plan: &'a Plan,
    /// What there is of each function that was made.
    pub kept: &'a [Option<Kept>],
}

impl Writer<'_> {
    /// The text of a source file. Empty where no function of it was made.
    pub fn source(&self, file: usize) -> Vec<u8> {
        let functions = self.plan.functions.of(file).iter();
        let made = functions.filter_map(|number| Some((number, self.kept(*number)?)));
        let mut text = Vec::new();
        if made.clone().next().is_some() || self.defined(file).next().is_some() {
            text.extend(self.top(file).bytes());
        }
        for (number, kept) in made {
            text.push(b'\n');
            if kept.has_c() && !self.plan.shared[*number as usize] {
                text.extend(b"static ");
            }
            text.extend_from_slice(kept.text().as_bytes());
            // The empty line that ends each function stands before it here.
            text.pop();
        }
        text
    }

    /// The text of the header of a file. Empty where others use nothing of it.
    pub fn header(&self, file: usize) -> String {
        if !self.plan.is_used(file) {
            return String::new();
        }
        let functions = self.plan.functions.of(file).iter();
        let shared = functions.filter(|number| self.plan.shared[**number as usize]);
        let shared = shared.filter(|number| self.foreign(**number).is_none());
        let mut headers = Headers::default();
        let kept = shared.clone();
        let kept = kept.filter_map(|number| self.kept(*number));
        kept.for_each(|kept| headers.add_named(kept));
        let globals = self.defined(file).filter(|placed| placed.is_shared);
        let mut out = START.to_owned();
        put_block(&mut out, headers.lines());
        put_block(&mut out, self.named(Some(file), shared.clone()).into_iter());
        put_structures(&mut out, self.structures(file, true));
        put_block(
            &mut out,
            globals.map(|placed| self.data.declaration(BORROWED, placed.global) + ";"),
        );
        put_block(&mut out, shared.map(|number| self.prototype(*number)));
        out
    }

    /// All that stands before the functions of a source file.
    fn top(&self, file: usize) -> String {
        let needs = self.needs(file);
        let mut out = "#include \"ouro.h\"\n".to_owned();
        if self.plan.is_used(file) {
            // Writing to a string never fails.
            let _ = writeln!(out, "#include \"{}\"", self.plan.headers[file]);
        }
        let early = needs.early.iter().map(|number| self.early(*number));
        let ahead = self.ahead(file).into_iter();
        let ahead = ahead.map(|placed| self.declared(placed));
        put_block(&mut out, needs.headers.lines());
        put_block(
            &mut out,
            needs
                .others
                .iter()
                .map(|name| format!("#include \"{name}\"")),
        );
        put_structures(&mut out, self.structures(file, false));
        put_block(&mut out, needs.told.into_values());
        put_block(
            &mut out,
            needs.unknown.values().map(|one| one.declaration()),
        );
        put_block(&mut out, early);
        put_block(&mut out, ahead);
        put_block(&mut out, self.definitions(file));
        out
    }

    /// The lines that define what a file has in memory.
    fn definitions(&self, file: usize) -> impl Iterator<Item = String> {
        self.defined(file)
            .filter_map(|placed| match self.word(placed) {
                // If others use it too, the header says that.
                BORROWED => (!placed.is_shared).then(|| self.declared(placed)),
                word => Some(self.data.definition(word, placed.global)),
            })
    }

    /// The word before something in memory. What the loader copies there is a
    /// library's.
    fn word(&self, placed: &Placed) -> &'static str {
        let program = self.data.ground().program;
        if program.is_copied(placed.global.address) {
            BORROWED
        } else if placed.is_shared {
            ""
        } else {
            "static "
        }
    }

    fn declared(&self, placed: &Placed) -> String {
        self.data.declaration(self.word(placed), placed.global) + ";"
    }

    /// What a file has in memory that something before it holds the address
    /// of.
    fn ahead(&self, file: usize) -> Vec<&Placed> {
        let named = self.defined(file).flat_map(|placed| {
            let named = placed.mentions.globals.iter();
            let later = named.filter(|global| global.address > placed.global.address);
            later.map(|global| self.plan.global(global.address))
        });
        let own = named.filter(|named| !named.is_shared);
        let mut ahead: Vec<&Placed> = own.collect();
        ahead.sort_unstable_by_key(|placed| placed.global.address);
        ahead.dedup_by_key(|placed| placed.global.address);
        ahead
    }

    /// What each function of a file mentions, and what all that it has in
    /// memory does, which stands before them.
    fn mentions(&self, file: usize) -> impl Iterator<Item = (Option<u32>, &Mentions)> {
        let data = self.defined(file).map(|placed| (None, &placed.mentions));
        let functions = self.plan.functions.of(file).iter();
        let functions =
            functions.map(|number| Some((Some(*number), &self.kept(*number)?.mentions)));
        data.chain(functions.flatten())
    }

    /// What a file needs to be told before.
    fn needs(&self, file: usize) -> Needs<'_> {
        let mut needs = Needs {
            taken: self.taken(file),
            ..Needs::default()
        };
        for (user, mentions) in self.mentions(file) {
            let functions = mentions.functions.iter();
            functions.for_each(|other| self.need(&mut needs, file, user, *other));
            let places = mentions.globals.iter();
            let places = places.map(|global| self.plan.global(global.address).file as usize);
            let others = places.filter(|place| *place != file);
            needs
                .others
                .extend(others.map(|place| &self.plan.headers[place][..]));
            mentions.outside.iter().for_each(|one| needs.outside(one));
            let types = mentions.types.iter();
            types.for_each(|ty| match self.home(ty) {
                Some(home) if home != file => {
                    needs.others.insert(&self.plan.headers[home]);
                }
                Some(_) => {}
                None => needs.headers.add_type(ty),
            });
        }
        needs
    }

    /// The headers of libraries that have a name which a file has for
    /// something of the program.
    fn taken(&self, file: usize) -> BTreeSet<&'static str> {
        let starts = self.data.ground().functions.starts();
        let own = self.plan.functions.of(file).iter();
        let named = self.mentions(file).flat_map(|(_, one)| &one.functions);
        let functions = own.chain(named).map(|number| starts[*number as usize]);
        let named = self.mentions(file).flat_map(|(_, one)| &one.globals);
        let globals = self.defined(file).map(|placed| &placed.global).chain(named);
        let addresses = functions.chain(globals.map(|global| global.address));
        addresses
            .flat_map(|address| self.headers_with(address))
            .collect()
    }

    /// The headers of libraries that have the name of what the program itself
    /// has at an address.
    fn headers_with(&self, address: u64) -> Vec<&'static str> {
        let ground = self.data.ground();
        let name = ground.program.name_at(address);
        let Some(name) = name.filter(|_| ground.header(address).is_none()) else {
            return Vec::new();
        };
        let name = ground.names.name(address, name);
        let variable = ouro_library::variable(&name).map(|one| one.header);
        let function = ouro_library::function(&name).map(Function::headers);
        let headers = function.unwrap_or_default().iter().copied();
        headers.chain(variable).collect()
    }

    /// Say what a file needs to be told of a function that one of its own
    /// mentions, or some data.
    fn need<'a>(&'a self, needs: &mut Needs<'a>, file: usize, user: Option<u32>, other: u32) {
        let place = self.plan.files.of[other as usize] as usize;
        let is_known = user.is_some_and(|user| self.is_known(other, user));
        let foreign = self.foreign(other);
        if place != file {
            needs.others.insert(&self.plan.headers[place]);
            if let Some(kept) = foreign {
                needs.headers.add_named(kept);
                let named = self.named(None, std::iter::once(&other)).into_iter();
                let told: Vec<String> = named.chain([self.prototype(other)]).collect();
                needs.told.insert(&kept.heading, told.join("\n"));
            }
        } else if (!self.plan.shared[other as usize] || foreign.is_some()) && !is_known {
            needs.early.insert(other);
        }
    }

    /// What there is of a function whose declaration only those can read who have the
    /// header of a library. So whoever calls it declares it, and no header of the program.
    fn foreign(&self, function: u32) -> Option<&Kept> {
        self.kept(function).filter(|kept| is_foreign(kept))
    }

    pub(super) fn kept(&self, function: u32) -> Option<&Kept> {
        self.kept[function as usize].as_ref()
    }

    fn has_c(&self, function: u32) -> bool {
        self.kept(function).is_some_and(Kept::has_c)
    }

    /// Whether a function is defined before another of its file, or is it.
    fn is_known(&self, function: u32, user: u32) -> bool {
        function <= user && self.has_c(function)
    }

    fn defined(&self, file: usize) -> impl Iterator<Item = &Placed> {
        let defined = self.plan.defined.of(file).iter();
        defined.map(|global| &self.plan.globals[*global as usize])
    }

    /// The declaration of a function that is used in its file before it is
    /// defined.
    fn early(&self, number: u32) -> String {
        let is_static = self.has_c(number) && !self.plan.shared[number as usize];
        let start = if is_static { "static " } else { "" };
        format!("{start}{}", self.prototype(number))
    }

    /// The declaration of a function. Of one that has no C nobody knows what it
    /// takes.
    fn prototype(&self, number: u32) -> String {
        if let Some(kept) = self.kept(number).filter(|kept| kept.has_c()) {
            return format!("{};", kept.heading);
        }
        let mut text = "uint64_t ".to_owned();
        let ground = self.data.ground();
        let start = ground.functions.starts()[number as usize];
        ground.function(start, &mut text);
        text + "(ANYTHING);"
    }
}

/// Write structures, each after an empty line.
pub(super) fn put_structures(out: &mut String, all: Vec<String>) {
    for structure in all {
        put_block(out, std::iter::once(structure));
    }
}

/// Put lines after an empty one, if there are any.
pub(super) fn put_block(out: &mut String, lines: impl Iterator<Item = String>) {
    for (at, line) in lines.enumerate() {
        out.push_str(if at == 0 { "\n" } else { "" });
        out.push_str(&line);
        out.push('\n');
    }
}
