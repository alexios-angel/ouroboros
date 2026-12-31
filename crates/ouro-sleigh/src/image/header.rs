//! The first words of an image, and the reading of one: whether the bytes are an
//! image at all.

use bytemuck::{Pod, Zeroable};

use super::{FORMAT, Image, WORD, words_of};
use crate::context;

/// `OUROIMG1` in ASCII, read as one number.
pub(super) const MAGIC: i64 = 0x4F55_524F_494D_4731;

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
pub(super) struct Header {
    pub magic: i64,
    pub format: i64,
    /// How many words come before the text, this header included.
    pub word_count: i64,
    /// How many bytes of text follow the words.
    pub text_bytes: i64,
    /// Width of the context register: a multiple of eight, at most [`context::WIDEST`].
    pub context_bits: i64,
    pub default_space: i64,
    pub default_space_size: i64,
    pub unique_space: i64,
    pub unique_base: i64,
    pub unique_mask: i64,
    pub space_count: i64,
    /// Reference to `space_count` words: the offset mask of each address space.
    pub space_masks: i64,
    /// Reference to the subtable every instruction starts in.
    pub root: i64,
    reserved: [i64; 3],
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
mod tests {
    use super::super::testing::with_empty_subtable;
    use super::*;

    fn bytes_of(words: &[i64]) -> Vec<u8> {
        words.iter().flat_map(|word| word.to_le_bytes()).collect()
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
}
