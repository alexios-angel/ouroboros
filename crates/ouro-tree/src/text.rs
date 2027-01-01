//! The texts of a tree: names, strings, comments.

use std::fmt::{Arguments, Write as _};
use std::hash::{BuildHasher as _, BuildHasherDefault};

use hashbrown::HashTable;
use rustc_hash::FxHasher;
use serde::{Deserialize, Serialize};

/// A text, by its place in [`Texts`]. Two are the same text exactly when they
/// are equal.
#[derive(Clone, Copy, PartialEq, Eq, Hash, PartialOrd, Ord, Debug, Serialize, Deserialize)]
pub struct Text(u32);

impl Text {
    /// No letters at all.
    pub const EMPTY: Self = Self(0);
    pub(crate) const CODE: Self = Self(1);
    pub(crate) const INT: Self = Self(2);
}

/// The texts [`Texts::clear`] leaves, which the constants above name.
const ALWAYS: [&str; 3] = ["", "code", "int"];

/// Every text of a tree, each kept once, one after another.
#[derive(Clone, Debug, Serialize, Deserialize)]
#[serde(from = "Vec<String>", into = "Vec<String>")]
pub struct Texts {
    letters: String,
    /// Where each text ends. It starts where the one before it ends.
    ends: Vec<u32>,
    known: HashTable<Text>,
}

fn hash(text: &str) -> u64 {
    BuildHasherDefault::<FxHasher>::default().hash_one(text)
}

impl Default for Texts {
    fn default() -> Self {
        let mut made = Self {
            letters: String::new(),
            ends: Vec::new(),
            known: HashTable::new(),
        };
        made.clear();
        made
    }
}

impl Texts {
    /// Forget every text but those that always are there.
    pub fn clear(&mut self) {
        self.letters.clear();
        self.ends.clear();
        self.known.clear();
        for text in ALWAYS {
            self.add(text);
        }
    }

    /// The text of these letters.
    pub fn add(&mut self, letters: &str) -> Text {
        let hashed = hash(letters);
        let same = |text: &Text| self.get(*text) == letters;
        if let Some(found) = self.known.find(hashed, same) {
            return *found;
        }
        self.letters.push_str(letters);
        self.keep_last(hashed)
    }

    /// The text that `write!` would make of this.
    pub fn format(&mut self, letters: Arguments<'_>) -> Text {
        let start = self.letters.len();
        // Writing to a string never fails.
        let _ = self.letters.write_fmt(letters);
        let (before, new) = self.letters.split_at(start);
        let (hashed, ends) = (hash(new), &self.ends);
        let same = |text: &Text| spelled(before, ends, *text) == new;
        if let Some(found) = self.known.find(hashed, same).copied() {
            self.letters.truncate(start);
            return found;
        }
        self.keep_last(hashed)
    }

    /// Have the letters after those of all texts be one more.
    fn keep_last(&mut self, hashed: u64) -> Text {
        let made = Text(self.ends.len() as u32);
        self.ends.push(self.letters.len() as u32);
        let (letters, ends) = (&self.letters, &self.ends);
        self.known
            .insert_unique(hashed, made, |text| hash(spelled(letters, ends, *text)));
        made
    }

    /// The letters of a text.
    #[must_use]
    pub fn get(&self, text: Text) -> &str {
        spelled(&self.letters, &self.ends, text)
    }

    /// The letters of every text.
    pub fn iter(&self) -> impl Iterator<Item = &str> {
        (0..self.ends.len()).map(|at| self.get(Text(at as u32)))
    }
}

impl From<Texts> for Vec<String> {
    fn from(texts: Texts) -> Self {
        texts.iter().map(str::to_owned).collect()
    }
}

/// The texts at the places they had. That is so when no text comes twice, and
/// those that always are there come first.
impl From<Vec<String>> for Texts {
    fn from(all: Vec<String>) -> Self {
        let mut made = Self::default();
        for text in all {
            made.add(&text);
        }
        made
    }
}

fn spelled<'a>(letters: &'a str, ends: &[u32], text: Text) -> &'a str {
    let at = text.0 as usize;
    let start = if at == 0 { 0 } else { ends[at - 1] };
    &letters[start as usize..ends[at] as usize]
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn a_text_is_kept_once() {
        let mut texts = Texts::default();
        let (one, other) = (texts.add("counter"), texts.add("count"));
        assert_eq!(texts.format(format_args!("count{}", "er")), one);
        assert_ne!(one, other);
        assert_eq!((texts.get(one), texts.get(other)), ("counter", "count"));
        assert_eq!(texts.add(""), Text::EMPTY);
        assert_eq!(texts.add("code"), Text::CODE);
    }

    #[test]
    fn what_is_cleared_is_forgotten() {
        let mut texts = Texts::default();
        let before = texts.add("before");
        texts.clear();
        assert_eq!(texts.add("after"), before);
        assert_eq!(texts.get(before), "after");
        assert_eq!(texts.get(Text::INT), "int");
    }
}
