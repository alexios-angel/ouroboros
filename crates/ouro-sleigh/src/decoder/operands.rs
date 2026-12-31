//! What stands after an instruction's mnemonic: its operands, and what each shows.
//!
//! This is what Ghidra tells a script of an operand, so the rules are Ghidra's.

use ouro_core::Opcode;

use super::eval::Point;
use super::handles::Handle;
use super::node::NodeId;
use super::{Stop, View};
use crate::Number;
use crate::image::{
    ConstantKind, Constructor, HandleField, Piece, SymbolKind, Template, TemplateOp,
};
use crate::pcode::{CONST_SPACE, Varnode};

/// One piece of what stands after the mnemonic.
#[derive(Clone, Debug, PartialEq, Eq)]
pub enum Printed {
    /// Text before, between or after the operands.
    Text(String),
    /// An operand.
    Operand(Operand),
}

/// One operand, as the instruction prints it.
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct Operand {
    /// What it prints, in order.
    pub shown: Vec<Shown>,
    /// What it stands for in p-code. `None` where its constructor exports nothing.
    pub handle: Option<Handle>,
    /// Whether the specification says that it is an address in code.
    pub code: bool,
    /// Whether a computed branch or call of its constructor goes where it points.
    pub indirect: bool,
}

/// One thing that an operand prints.
#[derive(Clone, Debug, PartialEq, Eq)]
pub enum Shown {
    /// Text.
    Text(String),
    /// A register, an address, or a number as wide as it is printed.
    Value(Varnode),
}

/// One thing that an operand prints, while the constructors around it may still
/// change how it is shown.
enum Thing<'a> {
    Text(&'a str),
    Value(Value),
}

struct Value {
    space: u32,
    offset: Number,
    size: Number,
    /// How many bytes the operand takes, where no symbol says what it is.
    length: u32,
    /// Whether a constructor further out may still show it as an address.
    open: bool,
}

impl<'a> View<'a> {
    /// What stands after the mnemonic, with adjoining text in one piece.
    pub(super) fn printed(&self) -> Result<Vec<Printed>, Stop> {
        let node = self.printer()?;
        let mut printed = Vec::new();
        for piece in self.constructor(node).pieces_after_separator() {
            match (piece, printed.last_mut()) {
                (Piece::Text(text), Some(Printed::Text(before))) => before.push_str(text),
                (Piece::Text(""), _) => {}
                (Piece::Text(text), _) => printed.push(Printed::Text(text.to_owned())),
                (Piece::Operand(index), _) => {
                    printed.push(Printed::Operand(self.operand_shown(node, index)?));
                }
            }
        }
        Ok(printed)
    }

    fn operand_shown(&self, node: NodeId, index: usize) -> Result<Operand, Stop> {
        let constructor = self.constructor(node);
        let mut things = Vec::new();
        self.list_operand(node, index, &mut things)?;
        let shown = things.into_iter().map(|thing| self.shown(thing));
        let child = self.child(node, index)?;
        Ok(Operand {
            shown: shown.collect::<Result<_, _>>()?,
            handle: self.exports(child)?.then(|| self.tree[child].handle),
            code: self.printed_operand(node, index)?.is_code(),
            indirect: goes_through(constructor, index),
        })
    }

    /// Add what operand `index` of the constructor at `node` prints.
    fn list_operand(
        &self,
        node: NodeId,
        index: usize,
        things: &mut Vec<Thing<'a>>,
    ) -> Result<(), Stop> {
        let operand = self.printed_operand(node, index)?;
        let child = self.child(node, index)?;
        if operand.subtable().is_some() {
            return self.list_constructor(child, things);
        }
        let symbol = operand.symbol();
        if let Some(symbol) = symbol.filter(|symbol| symbol.kind() == SymbolKind::NameList) {
            let name = self.name_picked(symbol, Point::Node(child))?;
            things.extend((!name.is_empty()).then_some(Thing::Text(name)));
            return Ok(());
        }
        let node = &self.tree[child];
        things.push(Thing::Value(Value {
            space: node.handle.space,
            offset: node.handle.value,
            size: node.handle.size,
            length: if symbol.is_none() { node.length } else { 0 },
            open: true,
        }));
        Ok(())
    }

    /// Add what the constructor at `node` prints. Where that is one value, and the
    /// constructor exports it as the address of a varnode, it is shown as that address.
    fn list_constructor(&self, node: NodeId, things: &mut Vec<Thing<'a>>) -> Result<(), Stop> {
        // The operands that print something, each with where its things are.
        let mut printing = Vec::new();
        for piece in self.constructor(node).pieces() {
            match piece {
                Piece::Text(text) => {
                    things.extend((!text.is_empty()).then_some(Thing::Text(text)));
                }
                Piece::Operand(index) => {
                    let before = things.len();
                    self.list_operand(node, index, things)?;
                    let printed = before..things.len();
                    printing.extend((!printed.is_empty()).then_some((index, printed)));
                }
            }
        }
        let [(index, range)] = &printing[..] else {
            return Ok(());
        };
        let mut values = things[range.clone()]
            .iter_mut()
            .filter_map(|thing| match thing {
                Thing::Value(value) => Some(value),
                Thing::Text(_) => None,
            });
        match (values.next(), values.next()) {
            (Some(value), None) => self.show_exported(node, *index, value),
            _ => Ok(()),
        }
    }

    /// Show the one value that the constructor at `node` prints, by its operand
    /// `index`, as the varnode the constructor exports, where it is its address.
    fn show_exported(&self, node: NodeId, index: usize, value: &mut Value) -> Result<(), Stop> {
        let template = self.constructor(node).template();
        let Some(result) = template.and_then(Template::result).filter(|_| value.open) else {
            return Ok(());
        };
        let address = &result.pointer_offset;
        let is_temporary = result.space.kind() == ConstantKind::SpaceId
            && result.space.value() == self.image.unique_space();
        let is_address = address.is_handle() && address.operand() == index;
        if value.space != CONST_SPACE || is_temporary || !is_address {
            value.open = false;
            return Ok(());
        }
        // ponytail: the value needs no scaling while every space `ouro` reads is
        // addressed by the byte. Ghidra scales it by the size of the space's words.
        value.space = self.fix_space(&result.space, node)?;
        value.size = self.fix(&result.size, node)?;
        Ok(())
    }

    fn shown(&self, thing: Thing<'_>) -> Result<Shown, Stop> {
        let value = match thing {
            Thing::Text(text) => return Ok(Shown::Text(text.to_owned())),
            Thing::Value(value) => value,
        };
        let usual = Number::from(self.image.default_space().size);
        let size = match (value.space, value.size, value.length) {
            // A number of no size is as wide as its operand, or as an address.
            (CONST_SPACE, 0, 0) => usual,
            (CONST_SPACE, 0, length) => length.into(),
            (_, size, _) => size,
        };
        Ok(Shown::Value(Varnode {
            space: value.space,
            size: super::small(size)?,
            offset: value.offset as u64 & self.space_mask(value.space)?,
        }))
    }

    /// Whether `node` has a handle. A constructor has one where it exports something,
    /// and where that is an operand's handle passed on, where that operand has one.
    fn exports(&self, mut node: NodeId) -> Result<bool, Stop> {
        while self.tree[node].constructor.is_some() {
            let template = self.constructor(node).template();
            let Some(result) = template.and_then(Template::result) else {
                return Ok(false);
            };
            if !result.space.is_handle() || result.space.field() != HandleField::Space {
                return Ok(true);
            }
            node = self.child(node, result.space.operand())?;
        }
        Ok(true)
    }
}

/// Whether a computed branch or call of `constructor` goes through its operand `index`.
fn goes_through(constructor: Constructor<'_>, index: usize) -> bool {
    let mut ops = constructor.template().into_iter().flat_map(Template::ops);
    ops.any(|op| match op {
        TemplateOp::Op(op) if matches!(op.opcode, Opcode::BranchInd | Opcode::CallInd) => {
            let to = op.inputs.first().map(|to| &to.space);
            to.is_some_and(|space| space.is_handle() && space.operand() == index)
        }
        _ => false,
    })
}
