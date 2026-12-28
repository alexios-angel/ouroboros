//! Turns instruction bytes into p-code: the twin of `sleigh/decoder.py`.
//!
//! [`decode`] gives an [`Instruction`]: the tree of constructors that matched,
//! with the handle of each. P-code and text are produced from it when asked
//! for, as the Python's `Decoded` does, so an error in a template shows when
//! the p-code is asked for and not before.

mod emit;
mod eval;
mod flows;
mod handles;
mod node;
mod operands;
mod print;
mod resolve;

use crate::Number;
use crate::context::{Commit, Context};
use crate::image::{Image, Symbol};
use crate::pcode::PcodeOp;
pub use flows::{Flow, Flows};
pub use node::{Handle, Pointer};
use node::{NodeId, Tree};
pub use operands::{Operand, Printed, Shown};

/// How deep constructors may nest before the bytes are refused.
const MAX_DEPTH: usize = 64;

/// Why decoding stopped.
#[derive(Clone, Debug, PartialEq, Eq, thiserror::Error)]
pub enum Stop {
    /// The bytes are not an instruction.
    #[error("{0}")]
    Invalid(String),
    /// The language cannot be right, whatever the bytes are.
    #[error("the language is damaged: {0}")]
    Damaged(&'static str),
}

impl Stop {
    fn invalid(text: &str) -> Self {
        Self::Invalid(text.to_owned())
    }

    fn next2_is_not_available() -> Self {
        Self::invalid("the instruction after the next is not available")
    }

    /// The bytes pick an entry that the table of `symbol` does not have.
    fn no_entry(symbol: Symbol<'_>, value: Number) -> Self {
        Self::Invalid(format!("{} has no entry {value}", symbol.name()))
    }
}

/// One decoded instruction.
#[derive(Clone, Debug)]
pub struct Instruction {
    tree: Tree,
    length: u32,
    context: Context,
    commits: Vec<Commit>,
}

/// What an expression or a template can look at: the bytes, the place, the tree.
#[derive(Clone, Copy)]
struct View<'a> {
    image: &'a Image,
    data: &'a [u8],
    address: u64,
    /// The address after the instruction. While the tree is still being
    /// resolved the length is not known, and this is the instruction's own
    /// address, as it is in the Python.
    next_address: Number,
    context: Context,
    tree: &'a Tree,
}

/// Decode the instruction at the start of `data`, which sits at `address`.
///
/// `data` should hold as many bytes as the longest instruction; bytes past its
/// end read as zero.
///
/// # Errors
///
/// [`Stop::Invalid`] when the bytes are not an instruction, and
/// [`Stop::Damaged`] when the language has something no language can have.
pub fn decode(
    image: &Image,
    data: &[u8],
    address: u64,
    context: Context,
) -> Result<Instruction, Stop> {
    let mut resolver = resolve::Resolver::new(image, data, address, context);
    let root = resolver.resolve_root()?;
    let length = resolver.tree[root].length;
    if length == 0 || length as usize > data.len() {
        return Err(Stop::Invalid(format!(
            "instruction at {address:#x} runs past the available bytes"
        )));
    }
    resolver.next_address = Number::from(address) + Number::from(length);
    resolver.fill_handles(root)?;
    let commits = resolver.commits()?;
    Ok(Instruction {
        tree: resolver.tree,
        length,
        context: resolver.context,
        commits,
    })
}

impl Instruction {
    /// How many bytes the instruction takes.
    #[must_use]
    pub fn length(&self) -> u32 {
        self.length
    }

    /// The context after the instruction's own changes to it.
    #[must_use]
    pub fn context(&self) -> Context {
        self.context
    }

    /// What the instruction changes in the context of code elsewhere.
    #[must_use]
    pub fn commits(&self) -> &[Commit] {
        &self.commits
    }

    /// Write the instruction's p-code into `ops`, replacing what is there.
    ///
    /// `image`, `data` and `address` must be the ones the instruction was
    /// decoded with. Repeats `Decoded.pcode`.
    ///
    /// # Errors
    ///
    /// As [`decode`].
    pub fn pcode(
        &self,
        image: &Image,
        data: &[u8],
        address: u64,
        ops: &mut Vec<PcodeOp>,
    ) -> Result<(), Stop> {
        emit::emit(self.view(image, data, address), Tree::ROOT, ops)
    }

    /// The instruction's mnemonic. Repeats `Decoded.mnemonic`.
    ///
    /// # Errors
    ///
    /// As [`decode`].
    pub fn mnemonic(&self, image: &Image, data: &[u8], address: u64) -> Result<String, Stop> {
        let mut text = String::new();
        self.view(image, data, address)
            .print(print::Part::Mnemonic, &mut text)?;
        Ok(text)
    }

    /// The disassembly: the mnemonic, a space and the operands. Repeats `Decoded.text`.
    ///
    /// # Errors
    ///
    /// As [`decode`].
    pub fn text(&self, image: &Image, data: &[u8], address: u64) -> Result<String, Stop> {
        let view = self.view(image, data, address);
        // The Python prints the operands first, so their error is the one a caller sees.
        let mut body = String::new();
        view.print(print::Part::Body, &mut body)?;
        let mut text = String::new();
        view.print(print::Part::Mnemonic, &mut text)?;
        if !body.is_empty() {
            text.push(' ');
            text.push_str(&body);
        }
        Ok(text)
    }

    /// What stands after the mnemonic: the operands, and the text around them.
    ///
    /// # Errors
    ///
    /// As [`decode`].
    pub fn printed(&self, image: &Image, data: &[u8], address: u64) -> Result<Vec<Printed>, Stop> {
        self.view(image, data, address).printed()
    }

    /// Where control can go from the instruction.
    ///
    /// # Errors
    ///
    /// As [`decode`].
    pub fn flows(&self, image: &Image, data: &[u8], address: u64) -> Result<Flows, Stop> {
        self.view(image, data, address).flows()
    }

    fn view<'a>(&'a self, image: &'a Image, data: &'a [u8], address: u64) -> View<'a> {
        View {
            image,
            data,
            address,
            next_address: Number::from(address) + Number::from(self.length),
            context: self.context,
            tree: &self.tree,
        }
    }
}

/// A size as a varnode holds it.
fn small(size: Number) -> Result<u32, Stop> {
    u32::try_from(size).map_err(|_| Stop::Damaged("a varnode of a size that is not a small number"))
}

impl<'a> View<'a> {
    /// The constructor that was picked at `node`.
    fn constructor(&self, node: NodeId) -> crate::image::Constructor<'a> {
        let id = self.tree[node]
            .constructor
            .expect("only nodes with a constructor are asked for one");
        self.image.constructor(id)
    }

    /// Child `index` of `node`, as far as the tree has been made.
    fn child(&self, node: NodeId, index: usize) -> Result<NodeId, Stop> {
        self.tree
            .child(node, index)
            .ok_or(Stop::Damaged("an operand is looked at before it is made"))
    }

    /// The mask that keeps an offset inside `space`.
    fn space_mask(&self, space: u32) -> Result<u64, Stop> {
        self.image
            .space_mask(i64::from(space))
            .ok_or(Stop::Damaged("a space the language does not have"))
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::image::testing::{header, image};

    /// An instruction of one byte, which sets the four highest bits of the context
    /// twice. After the first time they go to the address its byte says, and after the
    /// second time to the next instruction, with the lowest bit.
    fn two_changes() -> Image {
        const TOP: i64 = 0xF << 60;
        let mut words = header();
        words[16] = 0xFFFF; // the bits an address has
        let mut put = |record: &[i64]| {
            words.extend(record);
            (words.len() - record.len()) as i64
        };
        let wide = put(&[3, 0x15]);
        let ones = put(&[3, -1]);
        let signed_byte = put(&[1, 0, 1, 0, 1, 0, 0xFF, 7]);
        let end = put(&[5]);
        let next = put(&[4, 1, end, 0, 0, 0, 0]);
        let operand = put(&[0, -1, 1, 0, 0, signed_byte, 0]);
        let changes = put(&[
            [0, 0, TOP, 124, wide],
            [1, 0, TOP, 0, 0],
            [0, 0, TOP, 124, ones],
            [2, 1, TOP, 0, next],
        ]
        .concat());
        let constructor = put(&[1, -1, -1, 1, operand, 4, changes, 0, 0, 0]);
        words[12] = put(&[2, 1, constructor, 0, 0, 0, 0, 0]);
        image(words, "")
    }

    #[test]
    fn an_instruction_changes_its_own_context_and_that_of_code_elsewhere() {
        let decoded = decode(&two_changes(), &[0xF0], 8, Context(0xAB)).expect("an instruction");
        // Of 0x15 only what fits in the four bits is kept.
        let (five, all) = (Context(5 << 124), Context(0xF << 124));
        assert_eq!(decoded.context(), Context(all.0 | 0xAB));
        let reached = |address, mask, value| Commit {
            address,
            mask,
            value,
        };
        let both = Context(all.0 | 1);
        assert_eq!(
            decoded.commits(),
            [reached(0xFFF0, all, five), reached(9, both, both)]
        );
    }
}
