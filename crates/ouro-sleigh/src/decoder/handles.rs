//! Step two: work out what every node stands for in p-code.

use super::eval::Point;
use super::node::{NodeId, Tree};
use super::resolve::Resolver;
use super::{Stop, View};
use crate::Number;
use crate::context::Commit;
use crate::image::{
    Constant, ConstantKind, HandleField, HandleTemplate, Operand, Place, Symbol, SymbolKind,
    Template,
};
use crate::pcode::CONST_SPACE;

/// The varnode that holds the address of a memory operand, and where its value is loaded.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct Pointer {
    /// The space of the varnode that holds the address.
    pub space: u32,
    /// The size of that varnode.
    pub size: Number,
    /// The space of the temporary that the p-code loads the memory into.
    pub temp_space: u32,
    /// Where that temporary starts.
    pub temp_offset: Number,
}

/// What a node stands for in p-code.
///
/// With no `pointer` it is a varnode: `space`, `value` and `size`. With one it
/// is memory in `space`, at the address the pointer's varnode holds, and
/// `value` is that varnode's offset.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct Handle {
    /// Index of the space of the varnode, or of the memory.
    pub space: u32,
    /// How many bytes it is; zero for a number that has no size of its own.
    pub size: Number,
    /// The varnode's offset, a number, or the offset of the varnode that holds the address.
    pub value: Number,
    /// What holds the address, for memory at a computed one.
    pub pointer: Option<Pointer>,
}

impl Handle {
    /// What p-code sees of the operand: the space and offset of the varnode
    /// itself, or of the temporary that its memory was loaded into.
    pub(super) fn seen(&self) -> (u32, Number) {
        match &self.pointer {
            None => (self.space, self.value),
            Some(pointer) => (pointer.temp_space, pointer.temp_offset),
        }
    }

    /// The constant `value`, of no size yet.
    pub(super) fn constant(value: Number) -> Self {
        Self {
            space: CONST_SPACE,
            size: 0,
            value,
            pointer: None,
        }
    }

    /// The varnode at `value` in `space`.
    pub(super) fn varnode(space: u32, value: Number, size: Number) -> Self {
        Self {
            space,
            size,
            value,
            pointer: None,
        }
    }
}

impl Resolver<'_> {
    /// The changes for code elsewhere, once every node has its handle.
    pub fn commits(&self) -> Result<Vec<Commit>, Stop> {
        let view = self.view();
        let memory = view.space_mask(view.image.default_space().index as u32)?;
        let mut commits = Vec::new();
        for pending in &self.pending {
            let handle = match pending.place {
                Place::Operand(index) => *view.operand_handle_at(pending.node, index)?,
                Place::Symbol(symbol) => view.symbol_handle(symbol, Point::Node(Tree::ROOT))?,
            };
            commits.push(Commit {
                // A computed address may lie past either end of memory, and goes on from the
                // other end.
                address: handle.value as u64 & memory,
                mask: pending.mask,
                value: pending.value,
            });
        }
        Ok(commits)
    }

    /// Fill in the handle of `node` and of every node below it.
    ///
    /// The operands come first, in order, then the handle
    /// the constructor itself exports, which is made from theirs.
    pub fn fill_handles(&mut self, node: NodeId) -> Result<(), Stop> {
        let constructor = self.constructor(node);
        for (index, operand) in constructor.operands().enumerate() {
            let child = self.view().child(node, index)?;
            if operand.subtable().is_some() {
                self.fill_handles(child)?;
            } else {
                self.tree[child].handle = self.view().operand_handle(operand, child)?;
            }
        }
        if let Some(result) = constructor.template().and_then(Template::result) {
            self.tree[node].handle = self.view().exported_handle(result, node)?;
        }
        Ok(())
    }
}

impl<'a> View<'a> {
    /// The operand that `node` stands for. The root is none.
    pub(super) fn operand_of(&self, node: NodeId) -> Option<Operand<'a>> {
        let (parent, index) = self.tree.place_of(node)?;
        self.constructor(parent).operand(index)
    }

    /// The handle of an operand that is a symbol or an expression.
    fn operand_handle(&self, operand: Operand<'_>, child: NodeId) -> Result<Handle, Stop> {
        let point = Point::Node(child);
        if let Some(symbol) = operand.symbol() {
            return self.symbol_handle(symbol, point);
        }
        let expression = operand
            .expression()
            .ok_or(Stop::Damaged("an operand that is defined by nothing"))?;
        Ok(Handle::constant(self.eval(expression, point)?))
    }

    /// The handle a symbol stands for at `point`.
    fn symbol_handle(&self, symbol: Symbol<'_>, point: Point) -> Result<Handle, Stop> {
        let value = || match symbol.expression() {
            Some(expression) => self.eval(expression, point),
            None => Err(Stop::Damaged("a symbol with no expression")),
        };
        Ok(match symbol.kind() {
            SymbolKind::Varnode => fixed_varnode(symbol),
            SymbolKind::VarnodeList => {
                let value = value()?;
                let member = symbol.varnode_at(table_index(symbol, value)?);
                fixed_varnode(member.ok_or_else(|| Stop::no_entry(symbol, value))?)
            }
            SymbolKind::ValueMap => Handle::constant(Number::from(
                symbol.value_at(table_index(symbol, value()?)?),
            )),
            SymbolKind::Start | SymbolKind::End | SymbolKind::Next2 => {
                let space = self.image.default_space();
                Handle::varnode(space.index as u32, value()?, Number::from(space.size))
            }
            SymbolKind::Epsilon => Handle::constant(0),
            SymbolKind::Plain | SymbolKind::NameList => Handle::constant(value()?),
        })
    }

    /// The handle a constructor exports.
    fn exported_handle(&self, template: &HandleTemplate, node: NodeId) -> Result<Handle, Stop> {
        if template.pointer_space.kind() == ConstantKind::Real {
            // A varnode or a constant, possibly one operand passed on as it is.
            let space =
                if template.space.is_handle() && template.space.field() == HandleField::Space {
                    self.child_handle(node, &template.space)?.space
                } else {
                    self.fix_space(&template.space, node)?
                };
            let size = self.fix(&template.size, node)?;
            if template.pointer_offset.is_handle() {
                let passed_on = self.child_handle(node, &template.pointer_offset)?;
                return Ok(Handle {
                    space,
                    size,
                    value: passed_on.value,
                    pointer: passed_on.pointer,
                });
            }
            let value =
                self.fix(&template.pointer_offset, node)? & Number::from(self.space_mask(space)?);
            return Ok(Handle {
                space,
                size,
                value,
                pointer: None,
            });
        }

        let space = self.fix_space(&template.space, node)?;
        let size = self.fix(&template.size, node)?;
        let value = self.fix(&template.pointer_offset, node)?;
        let pointer_space = self.fix_space(&template.pointer_space, node)?;
        if pointer_space == CONST_SPACE {
            // The address is a constant, so the handle is a varnode after all.
            let value = value & Number::from(self.space_mask(space)?);
            return Ok(Handle {
                space,
                size,
                value,
                pointer: None,
            });
        }
        let pointer = Pointer {
            space: pointer_space,
            size: self.fix(&template.pointer_size, node)?,
            temp_space: self.fix_space(&template.temp_space, node)?,
            temp_offset: self.fix(&template.temp_offset, node)?,
        };
        Ok(Handle {
            space,
            size,
            value,
            pointer: Some(pointer),
        })
    }

    /// The number a template constant stands for at `node`.
    pub(super) fn fix(&self, constant: &Constant, node: NodeId) -> Result<Number, Stop> {
        Ok(match constant.kind() {
            ConstantKind::Real | ConstantKind::Relative => Number::from(constant.real()),
            ConstantKind::SpaceId => Number::from(constant.value()),
            ConstantKind::Handle => {
                let handle = self.child_handle(node, constant)?;
                let (space, offset) = handle.seen();
                match constant.field() {
                    HandleField::Space => Number::from(space),
                    HandleField::Offset => offset,
                    HandleField::Size => handle.size,
                    HandleField::OffsetPlus => offset_plus(handle, offset, constant.value()),
                }
            }
            ConstantKind::Start => Number::from(self.address),
            ConstantKind::Next => self.next_address,
            ConstantKind::Next2 => return Err(Stop::next2_is_not_available()),
            ConstantKind::CurrentSpace => Number::from(self.image.default_space().index),
            ConstantKind::CurrentSpaceSize => Number::from(self.image.default_space().size),
            ConstantKind::FlowOverride(kind) => {
                return Err(Stop::Invalid(format!(
                    "template constant {kind} needs a flow override"
                )));
            }
        })
    }

    /// The address space a template constant stands for at `node`.
    pub(super) fn fix_space(&self, constant: &Constant, node: NodeId) -> Result<u32, Stop> {
        match constant.kind() {
            ConstantKind::SpaceId => Ok(constant.value() as u32),
            ConstantKind::CurrentSpace => Ok(self.image.default_space().index as u32),
            ConstantKind::Handle if constant.field() == HandleField::Space => {
                Ok(self.child_handle(node, constant)?.seen().0)
            }
            _ => Err(Stop::invalid("a template constant is not an address space")),
        }
    }

    /// The handle of the operand that a handle constant names.
    pub(super) fn child_handle(
        &self,
        node: NodeId,
        constant: &Constant,
    ) -> Result<&'a Handle, Stop> {
        self.operand_handle_at(node, constant.operand())
    }

    /// The handle of operand `index` of the constructor at `node`.
    pub(super) fn operand_handle_at(&self, node: NodeId, index: usize) -> Result<&'a Handle, Stop> {
        let tree: &'a Tree = self.tree;
        Ok(&tree[self.child(node, index)?].handle)
    }
}

/// The symbol that defines an operand, when it has a table that an expression picks from.
pub(super) fn table_of(operand: Operand<'_>) -> Option<Symbol<'_>> {
    operand.symbol().filter(|symbol| {
        matches!(
            symbol.kind(),
            SymbolKind::VarnodeList | SymbolKind::ValueMap | SymbolKind::NameList
        )
    })
}

/// The handle of a varnode symbol.
fn fixed_varnode(symbol: Symbol<'_>) -> Handle {
    let (space, offset, size) = symbol.varnode();
    Handle::varnode(space as u32, Number::from(offset), Number::from(size))
}

/// The place in a symbol's table that an expression's value picks.
pub(super) fn table_index(symbol: Symbol<'_>, value: Number) -> Result<usize, Stop> {
    usize::try_from(value)
        .ok()
        .filter(|&index| index < symbol.table_len())
        .ok_or_else(|| Stop::no_entry(symbol, value))
}

/// A handle's offset moved by a template's "plus": the low 16 bits are bytes
/// to add to an address, the bits above them are bytes to drop from a constant.
fn offset_plus(handle: &Handle, offset: Number, plus: i64) -> Number {
    if handle.space != CONST_SPACE {
        return offset + Number::from(plus & 0xFFFF);
    }
    // Past its last byte a number goes on as its sign does.
    let dropped_bytes = (plus >> 16).clamp(0, 15);
    offset >> (8 * dropped_bytes)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn plus_adds_to_an_address_and_drops_bytes_of_a_constant() {
        let register = Handle::varnode(4, 0x10, 8);
        assert_eq!(offset_plus(&register, 0x10, 3), 0x13);
        // Only the low 16 bits are added to an address.
        assert_eq!(offset_plus(&register, 0x10, 0x2_0003), 0x13);
        let constant = Handle::constant(0x1234_5678);
        assert_eq!(offset_plus(&constant, 0x1234_5678, 0x2_0000), 0x1234);
        assert_eq!(offset_plus(&constant, -1, 0x1_0000), -1);
        let all = i64::MAX;
        assert_eq!(offset_plus(&constant, Number::from(u64::MAX), all), 0);
        assert_eq!(offset_plus(&constant, -5, all), -1);
    }
}
