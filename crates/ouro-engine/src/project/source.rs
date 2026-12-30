//! A source file, and the header with what others use of it.

use std::collections::BTreeSet;
use std::fmt::Write as _;

use ouro_library::Function;
use ouro_print::Names;

use super::Kept;
use super::mentions::Mentions;
use super::needs::{Headers, Needs};
use super::plan::{Placed, Plan};
use crate::ground::Ground;

/// Writes the files of a project.
pub(crate) struct Writer<'a> {
    pub ground: &'a Ground<'a>,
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
            text.extend(kept.text());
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
        let mut headers = Headers::default();
        let kept = shared.clone();
        let kept = kept.filter_map(|number| self.kept(*number));
        kept.for_each(|kept| headers.add_heading(kept));
        let globals = self.defined(file).filter(|placed| placed.is_shared);
        let mut out = "#pragma once\n\n#include \"ouro.h\"\n".to_owned();
        put_block(&mut out, headers.lines());
        put_block(
            &mut out,
            globals.map(|placed| format!("extern {};", self.declared(placed))),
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
        let own = |placed: &Placed| if placed.is_shared { "" } else { "static " };
        let globals = self.defined(file);
        let globals = globals.map(|placed| format!("{}{};", own(placed), self.declared(placed)));
        let early = needs.early.iter().map(|number| self.early(*number));
        put_block(&mut out, needs.headers.lines());
        put_block(
            &mut out,
            needs
                .others
                .iter()
                .map(|name| format!("#include \"{name}\"")),
        );
        put_block(&mut out, needs.told.into_values());
        put_block(
            &mut out,
            needs.unknown.values().map(|one| one.declaration()),
        );
        put_block(&mut out, globals);
        put_block(&mut out, early);
        out
    }

    /// What the functions of a file need to be told before.
    fn needs(&self, file: usize) -> Needs<'_> {
        let mut needs = Needs {
            taken: self.taken(file),
            ..Needs::default()
        };
        for number in self.plan.functions.of(file) {
            let Some(kept) = self.kept(*number) else {
                continue;
            };
            let Mentions {
                functions,
                globals,
                outside,
                types,
            } = &kept.mentions;
            functions
                .iter()
                .for_each(|other| self.need(&mut needs, *number, *other));
            let places = globals.iter();
            let places = places.map(|global| self.plan.global(global.address).file as usize);
            let others = places.filter(|place| *place != file);
            needs
                .others
                .extend(others.map(|place| &self.plan.headers[place][..]));
            outside.iter().for_each(|one| needs.outside(one));
            types.iter().for_each(|ty| needs.headers.add_type(ty));
        }
        needs
    }

    /// The headers of libraries that have a name which a file has for
    /// something of the program.
    fn taken(&self, file: usize) -> BTreeSet<&'static str> {
        let starts = self.ground.functions.starts();
        let own = self.plan.functions.of(file).iter();
        let mentions = own.clone().filter_map(|number| self.kept(*number));
        let mentions = mentions.map(|kept| &kept.mentions);
        let functions = own.chain(mentions.clone().flat_map(|one| &one.functions));
        let functions = functions.map(|number| starts[*number as usize]);
        let globals = mentions.flat_map(|one| &one.globals);
        let addresses = functions.chain(globals.map(|global| global.address));
        addresses
            .flat_map(|address| self.headers_with(address))
            .collect()
    }

    /// The headers of libraries that have the name of what the program itself
    /// has at an address.
    fn headers_with(&self, address: u64) -> Vec<&'static str> {
        let name = self.ground.program.name_at(address);
        let Some(name) = name.filter(|_| self.ground.header(address).is_none()) else {
            return Vec::new();
        };
        let name = self.ground.names.name(address, name);
        let variable = ouro_library::variable(&name).map(|one| one.header);
        let function = ouro_library::function(&name).map(Function::headers);
        let headers = function.unwrap_or_default().iter().copied();
        headers.chain(variable).collect()
    }

    /// Say what one function needs to be told of another that it mentions.
    fn need<'a>(&'a self, needs: &mut Needs<'a>, function: u32, other: u32) {
        let [file, place] = [function, other].map(|one| self.plan.files.of[one as usize]);
        if place != file {
            needs.others.insert(&self.plan.headers[place as usize]);
        } else if !self.plan.shared[other as usize] && !self.is_known(other, function) {
            needs.early.insert(other);
        }
    }

    fn kept(&self, function: u32) -> Option<&Kept> {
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
        let start = if self.has_c(number) { "static " } else { "" };
        format!("{start}{}", self.prototype(number))
    }

    /// The declaration of a function. Of one that has no C nobody knows what it
    /// takes.
    fn prototype(&self, number: u32) -> String {
        if let Some(kept) = self.kept(number).filter(|kept| kept.has_c()) {
            return format!("{};", kept.heading);
        }
        let mut text = "uint64_t ".to_owned();
        let start = self.ground.functions.starts()[number as usize];
        self.ground.function(start, &mut text);
        text + "(ANYTHING);"
    }

    /// How something in memory is declared.
    fn declared(&self, placed: &Placed) -> String {
        let mut name = String::new();
        self.ground.global(placed.global.address, &mut name);
        match placed.global.size {
            size @ (1 | 2 | 4 | 8) => format!("uint{}_t {name}", 8 * size),
            size => format!("uint8_t {name}[{size}]"),
        }
    }
}

/// Put lines after an empty one, if there are any.
fn put_block(out: &mut String, lines: impl Iterator<Item = String>) {
    for (at, line) in lines.enumerate() {
        out.push_str(if at == 0 { "\n" } else { "" });
        out.push_str(&line);
        out.push('\n');
    }
}
