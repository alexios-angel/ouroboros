//! Prints an instruction as text.

use std::fmt::Write as _;

use super::eval::Point;
use super::handles::table_index;
use super::node::NodeId;
use super::{Stop, View};
use crate::Number;
use crate::image::{Piece, Symbol, SymbolKind};

/// Which half of an instruction's text to print.
#[derive(Clone, Copy, PartialEq, Eq)]
pub(super) enum Part {
    /// What comes before the first space: `MOV`.
    Mnemonic,
    /// What comes after it: `RAX,qword ptr [RBP + -0x8]`.
    Body,
}

impl View<'_> {
    /// Append one half of the text of the constructor at `node`. Repeats `_print`.
    pub(super) fn print(&self, node: NodeId, part: Part, text: &mut String) -> Result<(), Stop> {
        let constructor = self.constructor(node);
        if let Some(child) = constructor.flow_through() {
            return self.print(self.child(node, child)?, part, text);
        }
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
        let operand = self
            .constructor(node)
            .operand(index)
            .ok_or(Stop::Unsupported(
                "a constructor prints an operand it does not have",
            ))?;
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
            .ok_or(Stop::Unsupported("an operand that is defined by nothing"))?;
        push_number(text, self.eval(expression, point)?);
        Ok(())
    }

    /// Append what a symbol prints as at `point`. Repeats `_symbol_text`.
    fn print_symbol(
        &self,
        symbol: Symbol<'_>,
        point: Point,
        text: &mut String,
    ) -> Result<(), Stop> {
        let kind = symbol.kind();
        match kind {
            SymbolKind::Varnode => text.push_str(symbol.name()),
            SymbolKind::Epsilon => text.push('0'),
            _ => {
                let expression = symbol
                    .expression()
                    .ok_or(Stop::Unsupported("a symbol with no expression"))?;
                let value = self.eval(expression, point)?;
                match kind {
                    SymbolKind::VarnodeList => {
                        let member = symbol
                            .varnode_at(table_index(symbol, value)?)
                            .ok_or(Stop::Unsupported("a list entry that is left out"))?;
                        text.push_str(member.name());
                    }
                    // The Python prints the `None` that marks an entry left out.
                    SymbolKind::NameList => text.push_str(
                        symbol
                            .name_at(table_index(symbol, value)?)
                            .unwrap_or("None"),
                    ),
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
