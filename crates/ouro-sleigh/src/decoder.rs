//! Turns instruction bytes into p-code: the twin of `sleigh/decoder.py`.
//!
//! [`decode`] gives an [`Instruction`]: the tree of constructors that matched,
//! with the handle of each. P-code and text are produced from it when asked
//! for, as the Python's `Decoded` does, so an error in a template shows when
//! the p-code is asked for and not before.

mod emit;
mod eval;
mod handles;
mod node;
mod print;
mod resolve;

use crate::Number;
use crate::image::Image;
use crate::pcode::PcodeOp;
use node::{NodeId, Tree};

/// How deep constructors may nest before the bytes are refused.
const MAX_DEPTH: usize = 64;

/// Why decoding stopped.
#[derive(Clone, Debug, PartialEq, Eq, thiserror::Error)]
pub enum Stop {
    /// The bytes are not an instruction. The Python raises `DecodeError` with this text.
    #[error("{0}")]
    Invalid(String),
    /// The reference does something here that this crate does not repeat, so
    /// the Python must be asked for this instruction. The text says what.
    #[error("left to the Python decoder: {0}")]
    Unsupported(&'static str),
}

impl Stop {
    fn invalid(text: &str) -> Self {
        Self::Invalid(text.to_owned())
    }

    fn next2_is_not_available() -> Self {
        Self::invalid("the instruction after the next is not available")
    }
}

/// One decoded instruction.
#[derive(Clone, Debug)]
pub struct Instruction {
    tree: Tree,
    length: u32,
    context: u64,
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
    context: u64,
    tree: &'a Tree,
}

/// Decode the instruction at the start of `data`, which sits at `address`.
///
/// `data` should hold as many bytes as the longest instruction; bytes past its
/// end read as zero. Repeats `Decoder.decode`, for a caller that gives no
/// `next2`.
///
/// # Errors
///
/// [`Stop::Invalid`] when the bytes are not an instruction, and
/// [`Stop::Unsupported`] when the Python must be asked instead.
pub fn decode(image: &Image, data: &[u8], address: u64, context: u64) -> Result<Instruction, Stop> {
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
    Ok(Instruction {
        tree: resolver.tree,
        length,
        context: resolver.context,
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
    pub fn context(&self) -> u64 {
        self.context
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
            .print(Tree::ROOT, print::Part::Mnemonic, &mut text)?;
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
        view.print(Tree::ROOT, print::Part::Body, &mut body)?;
        let mut text = String::new();
        view.print(Tree::ROOT, print::Part::Mnemonic, &mut text)?;
        if !body.is_empty() {
            text.push(' ');
            text.push_str(&body);
        }
        Ok(text)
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
        self.tree.child(node, index).ok_or(Stop::Unsupported(
            "an operand is looked at before it is made",
        ))
    }

    /// The mask that keeps an offset inside `space`.
    fn space_mask(&self, space: u32) -> Result<u64, Stop> {
        self.image
            .space_mask(i64::from(space))
            .ok_or(Stop::Unsupported("a space the language does not have"))
    }
}
