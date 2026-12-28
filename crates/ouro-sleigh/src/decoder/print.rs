//! Prints an instruction as text.

use std::fmt::Write as _;

use super::eval::Point;
use super::handles::table_index;
use super::node::{NodeId, Tree};
use super::{Stop, View};
use crate::Number;
use crate::image::{Operand, Piece, Symbol, SymbolKind};

/// Which half of an instruction's text to print.
#[derive(Clone, Copy, PartialEq, Eq)]
pub(super) enum Part {
    /// What comes before the first space: `MOV`.
    Mnemonic,
    /// What comes after it: `RAX,qword ptr [RBP + -0x8]`.
    Body,
}

impl<'a> View<'a> {
    /// The place in the tree whose constructor prints the instruction.
    pub(super) fn printer(&self) -> Result<NodeId, Stop> {
        let mut node = Tree::ROOT;
        while let Some(child) = self.constructor(node).flow_through() {
            node = self.child(node, child)?;
        }
        Ok(node)
    }

    /// Append one half of the instruction's text.
    pub(super) fn print(&self, part: Part, text: &mut String) -> Result<(), Stop> {
        let node = self.printer()?;
        let constructor = self.constructor(node);
        let pieces = match part {
            Part::Mnemonic => constructor.pieces_before_separator(),
            Part::Body => constructor.pieces_after_separator(),
        };
        for piece in pieces {
            self.print_piece(node, piece, text)?;
        }
        Ok(())
    }

    /// Append one piece of the constructor at `node`. Repeats `_piece`.
    fn print_piece(&self, node: NodeId, piece: Piece<'_>, text: &mut String) -> Result<(), Stop> {
        let index = match piece {
            Piece::Text(literal) => {
                text.push_str(literal);
                return Ok(());
            }
            Piece::Operand(index) => index,
        };
        let operand = self.printed_operand(node, index)?;
        let child = self.child(node, index)?;
        if operand.subtable().is_some() {
            // An operand that is itself a constructor is printed whole.
            for inner in self.constructor(child).pieces() {
                self.print_piece(child, inner, text)?;
            }
            return Ok(());
        }
        let point = Point::Node(child);
        if let Some(symbol) = operand.symbol() {
            return self.print_symbol(symbol, point, text);
        }
        let expression = operand
            .expression()
            .ok_or(Stop::Damaged("an operand that is defined by nothing"))?;
        push_number(text, self.eval(expression, point)?);
        Ok(())
    }

    /// Operand `index` of the constructor at `node`, which prints it.
    pub(super) fn printed_operand(&self, node: NodeId, index: usize) -> Result<Operand<'a>, Stop> {
        let operand = self.constructor(node).operand(index);
        operand.ok_or(Stop::Damaged(
            "a constructor prints an operand it does not have",
        ))
    }

    /// The name that a list of names gives at `point`.
    pub(super) fn name_picked(&self, symbol: Symbol<'a>, point: Point) -> Result<&'a str, Stop> {
        let expression = symbol
            .expression()
            .ok_or(Stop::Damaged("a symbol with no expression"))?;
        let value = self.eval(expression, point)?;
        let name = symbol.name_at(table_index(symbol, value)?);
        name.ok_or_else(|| Stop::no_entry(symbol, value))
    }

    /// Append what a symbol prints as at `point`. Repeats `_symbol_text`.
    fn print_symbol(
        &self,
        symbol: Symbol<'a>,
        point: Point,
        text: &mut String,
    ) -> Result<(), Stop> {
        let kind = symbol.kind();
        match kind {
            SymbolKind::Varnode => text.push_str(symbol.name()),
            SymbolKind::Epsilon => text.push('0'),
            SymbolKind::NameList => text.push_str(self.name_picked(symbol, point)?),
            _ => {
                let expression = symbol
                    .expression()
                    .ok_or(Stop::Damaged("a symbol with no expression"))?;
                let value = self.eval(expression, point)?;
                match kind {
                    SymbolKind::VarnodeList => {
                        let member = symbol.varnode_at(table_index(symbol, value)?);
                        let member = member.ok_or_else(|| Stop::no_entry(symbol, value))?;
                        text.push_str(member.name());
                    }
                    SymbolKind::ValueMap => push_number(
                        text,
                        Number::from(symbol.value_at(table_index(symbol, value)?)),
                    ),
                    _ => push_number(text, value),
                }
            }
        }
        Ok(())
    }
}

/// Append a number as the Python's `_number` writes it: `0x1f`, `-0x8`.
fn push_number(text: &mut String, value: Number) {
    let sign = if value < 0 { "-" } else { "" };
    write!(text, "{sign}0x{:x}", value.unsigned_abs()).expect("writing to a string cannot fail");
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn numbers_print_in_hex_with_the_sign_in_front() {
        let mut text = String::new();
        push_number(&mut text, 31);
        push_number(&mut text, -8);
        push_number(&mut text, 0);
        push_number(&mut text, Number::from(u64::MAX));
        assert_eq!(text, "0x1f-0x80x00xffffffffffffffff");
    }
}
