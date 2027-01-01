//! A processor language as one flat run of 64-bit words.
//!
//! `src/ouroboros/sleigh/image.py` lays a compiled language (a `.psla` file)
//! out as an *image*, and this module reads one in place. Nothing is unpacked
//! into objects: a [`Constructor`], an [`Operand`] or a [`Symbol`] is a typed
//! window onto a few words, so loading a language costs one copy of its bytes.
//!
//! # Layout
//!
//! ```text
//! words 0..16        the header
//! words 16..N        records, found through references
//! bytes after that   UTF-8 text: mnemonics, register names, punctuation
//! ```
//!
//! Every word is a little-endian `i64`. A *reference* is the place of a record,
//! counted in words from the start of the image; zero means "none". A *text
//! reference* packs a start and a length in bytes into one word:
//! `start << 32 | length`. Bits of the context register take two words, the low
//! half first. Each record is described at the type that reads it.
//!
//! When the layout changes, [`FORMAT`] goes up here and in `image.py` together.
//!
//! # Damaged images
//!
//! [`Image::parse`] checks the header and no more. A reference that points
//! outside the image makes the accessor that follows it panic; it cannot read
//! foreign memory. The Python checks an image's checksum before handing it
//! over, and `ouro-python` turns a panic into an error.

mod constructor;
mod expression;
mod symbol;
mod template;
mod tree;

use bytemuck::{Pod, Zeroable};

use crate::context::{self, Context};
pub use constructor::{Constructor, ContextChange, Operand, Piece, Pieces, Place};
pub(crate) use expression::Cut;
pub use expression::{BinaryOperator, ContextField, Expression, TokenField, wrap_signed_64};
pub use symbol::{MISSING_VALUE, Symbol, SymbolKind};
pub use template::{
    Constant, ConstantKind, HandleField, HandleTemplate, OpTemplate, Template, TemplateOp,
    VarnodeShape, VarnodeTemplate,
};
pub use tree::Subtable;

/// The layout this crate reads. `sleigh/image.py` writes the same number.
pub const FORMAT: i64 = 3;

/// `OUROIMG1` in ASCII, read as one number.
const MAGIC: i64 = 0x4F55_524F_494D_4731;

const WORD: usize = size_of::<i64>();

/// Why bytes could not be read as an image.
#[derive(Clone, Copy, Debug, PartialEq, Eq, thiserror::Error)]
pub enum ImageError {
    /// There are fewer bytes than a header.
    #[error("the image is cut short")]
    Truncated,
    /// The bytes do not start with the image's mark.
    #[error("these bytes are not a language image")]
    NotAnImage,
    /// The image was written for another version of this crate.
    #[error("the image has layout {found}, and this build reads layout {FORMAT}")]
    Format {
        /// The layout number the image carries.
        found: i64,
    },
    /// The sizes in the header do not add up to the bytes given.
    #[error("the image's size does not match its header")]
    Size,
    /// The text section is not UTF-8.
    #[error("the image's text is not UTF-8")]
    Text,
    /// A header field has a value no language can have.
    #[error("the image's header is wrong: {0}")]
    Header(&'static str),
}

/// The first sixteen words of an image.
#[derive(Clone, Copy, Pod, Zeroable)]
#[repr(C)]
struct Header {
    magic: i64,
    format: i64,
    /// How many words come before the text, this header included.
    word_count: i64,
    /// How many bytes of text follow the words.
    text_bytes: i64,
    /// Width of the context register: a multiple of eight, at most [`context::WIDEST`].
    context_bits: i64,
    default_space: i64,
    default_space_size: i64,
    unique_space: i64,
    unique_base: i64,
    unique_mask: i64,
    space_count: i64,
    /// Reference to `space_count` words: the offset mask of each address space.
    space_masks: i64,
    /// Reference to the subtable every instruction starts in.
    root: i64,
    reserved: [i64; 3],
}

/// Where a constructor lies in the image.
///
/// Two constructors are the same one exactly when their ids are equal.
#[derive(Clone, Copy, PartialEq, Eq, Hash, Debug)]
pub struct ConstructorId(u32);

/// Where a symbol lies in the image.
#[derive(Clone, Copy, PartialEq, Eq, Hash, Debug)]
pub struct SymbolId(u32);

/// Where a pattern expression lies in the image.
#[derive(Clone, Copy, PartialEq, Eq, Hash, Debug)]
pub struct ExpressionId(u32);

/// An address space, as far as the decoder needs to know it.
#[derive(Clone, Copy, PartialEq, Eq, Debug)]
pub struct Space {
    /// Its number in the language.
    pub index: i64,
    /// How many bytes an address in it takes.
    pub size: i64,
}

/// A processor language, ready to decode with.
pub struct Image {
    words: Vec<i64>,
    text: String,
    header: Header,
}

impl Image {
    /// Read an image from the bytes `sleigh/image.py` wrote.
    ///
    /// # Errors
    ///
    /// An [`ImageError`] when the bytes are not an image of this [`FORMAT`].
    pub fn parse(bytes: &[u8]) -> Result<Self, ImageError> {
        let head = bytes
            .get(..size_of::<Header>())
            .ok_or(ImageError::Truncated)?;
        let mut head_words = [0_i64; words_of::<Header>()];
        for (word, value) in head_words.iter_mut().zip(words_in(head)) {
            *word = value;
        }
        let header: Header = bytemuck::cast(head_words);
        if header.magic != MAGIC {
            return Err(ImageError::NotAnImage);
        }
        if header.format != FORMAT {
            return Err(ImageError::Format {
                found: header.format,
            });
        }
        let word_bytes = usize::try_from(header.word_count)
            .ok()
            .and_then(|count| count.checked_mul(WORD))
            .filter(|&size| size >= size_of::<Header>() && size <= bytes.len())
            .ok_or(ImageError::Size)?;
        if usize::try_from(header.text_bytes) != Ok(bytes.len() - word_bytes) {
            return Err(ImageError::Size);
        }
        let (word_part, text_part) = bytes.split_at(word_bytes);
        let image = Self {
            words: words_in(word_part).collect(),
            text: String::from_utf8(text_part.to_vec()).map_err(|_| ImageError::Text)?,
            header,
        };
        image.check_header()?;
        Ok(image)
    }

    fn check_header(&self) -> Result<(), ImageError> {
        let header = &self.header;
        let inside = |reference: i64, count: i64| {
            reference > 0
                && count >= 0
                && reference
                    .checked_add(count)
                    .is_some_and(|end| end <= header.word_count)
        };
        let width = header.context_bits;
        if !(0..=context::WIDEST).contains(&width) || width % 8 != 0 {
            return Err(ImageError::Header(
                "the context register is not 0 to 128 bits wide",
            ));
        }
        if !inside(header.space_masks, header.space_count) {
            return Err(ImageError::Header(
                "the address spaces lie outside the image",
            ));
        }
        if !inside(header.root, 2) {
            return Err(ImageError::Header(
                "the first subtable lies outside the image",
            ));
        }
        Ok(())
    }

    /// Width of the context register in bits.
    #[must_use]
    pub fn context_bits(&self) -> u32 {
        self.header.context_bits as u32
    }

    /// The space instructions and their jump targets live in.
    #[must_use]
    pub fn default_space(&self) -> Space {
        Space {
            index: self.header.default_space,
            size: self.header.default_space_size,
        }
    }

    /// The index of the space that temporaries live in.
    #[must_use]
    pub fn unique_space(&self) -> i64 {
        self.header.unique_space
    }

    /// The first offset in the unique space that the specification does not use itself.
    #[must_use]
    pub fn unique_base(&self) -> u64 {
        self.header.unique_base as u64
    }

    /// The bits of an instruction's address that are mixed into its temporaries.
    #[must_use]
    pub fn unique_mask(&self) -> u64 {
        self.header.unique_mask as u64
    }

    /// The mask that keeps an offset inside `space`, or `None` when the language has no such space.
    #[must_use]
    pub fn space_mask(&self, space: i64) -> Option<u64> {
        let index = usize::try_from(space)
            .ok()
            .filter(|&index| index < self.header.space_count as usize)?;
        Some(self.words[self.header.space_masks as usize + index] as u64)
    }

    /// The subtable every instruction starts in.
    #[must_use]
    pub fn root(&self) -> Subtable<'_> {
        Subtable::new(self, self.header.root as usize)
    }

    /// The constructor with this id.
    #[must_use]
    pub fn constructor(&self, id: ConstructorId) -> Constructor<'_> {
        Constructor::new(self, id)
    }

    /// The symbol with this id.
    #[must_use]
    pub fn symbol(&self, id: SymbolId) -> Symbol<'_> {
        Symbol::new(self, id.0 as usize)
    }

    /// The record of type `T` that starts at word `at`.
    fn record<T: Pod>(&self, at: usize) -> &T {
        &self.records(at, 1)[0]
    }

    /// `count` records of type `T`, lying back to back from word `at`.
    fn records<T: Pod>(&self, at: usize, count: usize) -> &[T] {
        bytemuck::cast_slice(&self.words[at..at + count * words_of::<T>()])
    }

    /// The text a text reference names.
    fn text(&self, reference: i64) -> &str {
        let (start, length) = (
            (reference >> 32) as usize,
            (reference & 0xFFFF_FFFF) as usize,
        );
        &self.text[start..start + length]
    }
}

/// Bits of the context register, as the image holds them.
#[derive(Clone, Copy, Pod, Zeroable)]
#[repr(C)]
struct ContextWords {
    low: i64,
    high: i64,
}

impl ContextWords {
    fn get(self) -> Context {
        Context(u128::from(self.high as u64) << 64 | u128::from(self.low as u64))
    }
}

/// How many words a record of type `T` takes.
const fn words_of<T>() -> usize {
    size_of::<T>() / WORD
}

/// A reference as a place, or `None` for the zero that means "none".
fn reference(word: i64) -> Option<usize> {
    (word != 0).then_some(word as usize)
}

/// The little-endian words that `bytes` hold. Bytes short of a last word are left out.
fn words_in(bytes: &[u8]) -> impl Iterator<Item = i64> {
    bytes
        .as_chunks::<WORD>()
        .0
        .iter()
        .map(|word| i64::from_le_bytes(*word))
}

#[cfg(test)]
pub(crate) mod testing {
    //! A hand-made image for unit tests: a header and whatever words a test adds.

    use super::{FORMAT, Image, MAGIC, WORD};

    /// Words of an image whose header is valid and whose first record starts at word 16.
    pub(crate) fn header() -> Vec<i64> {
        let mut words = vec![0; 16];
        words[0] = MAGIC;
        words[1] = FORMAT;
        words[4] = 64; // context bits
        words[10] = 1; // one address space,
        words[11] = 16; // whose mask is the first record,
        words[12] = 17; // followed by the first subtable, which a test adds.
        words.push(-1);
        words
    }

    /// Those words with a first subtable that holds no constructor.
    pub(crate) fn with_empty_subtable() -> Vec<i64> {
        let mut words = header();
        words.extend([2, 0]);
        words
    }

    /// The image those words and that text make.
    pub(crate) fn image(mut words: Vec<i64>, text: &str) -> Image {
        words[2] = words.len() as i64;
        words[3] = text.len() as i64;
        let mut bytes: Vec<u8> = words.iter().flat_map(|word| word.to_le_bytes()).collect();
        assert_eq!(bytes.len(), words.len() * WORD);
        bytes.extend(text.as_bytes());
        Image::parse(&bytes).expect("a valid test image")
    }
}

#[cfg(test)]
mod tests {
    use super::testing::{image, with_empty_subtable};
    use super::*;

    fn bytes_of(words: &[i64]) -> Vec<u8> {
        words.iter().flat_map(|word| word.to_le_bytes()).collect()
    }

    #[test]
    fn reads_a_header() {
        let image = image(with_empty_subtable(), "");
        assert_eq!(image.context_bits(), 64);
        assert_eq!(image.space_mask(0), Some(u64::MAX));
        assert_eq!(image.space_mask(1), None);
        assert_eq!(image.space_mask(-1), None);
    }

    #[test]
    fn refuses_what_is_not_an_image() {
        assert_eq!(Image::parse(&[0; 8]).err(), Some(ImageError::Truncated));
        assert_eq!(Image::parse(&[0; 200]).err(), Some(ImageError::NotAnImage));

        let mut words = with_empty_subtable();
        words[1] = FORMAT + 1;
        assert_eq!(
            Image::parse(&bytes_of(&words)).err(),
            Some(ImageError::Format { found: FORMAT + 1 })
        );

        let mut words = with_empty_subtable();
        words[2] = words.len() as i64 + 5;
        assert_eq!(
            Image::parse(&bytes_of(&words)).err(),
            Some(ImageError::Size)
        );
    }

    #[test]
    fn text_references_name_a_slice() {
        let image = image(with_empty_subtable(), "MOVRAX");
        assert_eq!(image.text(3), "MOV");
        assert_eq!(image.text(3 << 32 | 3), "RAX");
    }
}
