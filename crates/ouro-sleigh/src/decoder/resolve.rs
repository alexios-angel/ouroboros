//! Step one: pick the constructors of an instruction.

use super::eval::{Point, add_offset};
use super::node::{NodeId, Tree};
use super::{MAX_DEPTH, Stop, View};
use crate::Number;
use crate::image::{Constructor, Image, Operand, Symbol};

/// An instruction while its tree is being made.
pub(super) struct Resolver<'a> {
    image: &'a Image,
    data: &'a [u8],
    address: u64,
    pub next_address: Number,
    pub context: u64,
    pub tree: Tree,
}

impl<'a> Resolver<'a> {
    pub fn new(image: &'a Image, data: &'a [u8], address: u64, context: u64) -> Self {
        Self {
            image,
            data,
            address,
            next_address: Number::from(address),
            context,
            tree: Tree::new(),
        }
    }

    /// What an expression sees of the instruction as far as it is made.
    pub fn view(&self) -> View<'_> {
        View {
            image: self.image,
            data: self.data,
            address: self.address,
            next_address: self.next_address,
            context: self.context,
            tree: &self.tree,
        }
    }

    /// The constructor that was picked at `node`.
    pub fn constructor(&self, node: NodeId) -> Constructor<'a> {
        let id = self.tree[node]
            .constructor
            .expect("only nodes with a constructor are asked for one");
        self.image.constructor(id)
    }

    /// Pick the instruction's own constructor, and everything below it.
    pub fn resolve_root(&mut self) -> Result<NodeId, Stop> {
        let picked = self
            .image
            .root()
            .pick(self.data, 0, self.context)
            .ok_or_else(|| self.no_match())?;
        self.tree[Tree::ROOT].constructor = Some(picked);
        self.resolve(Tree::ROOT, 0)?;
        Ok(Tree::ROOT)
    }

    /// Pick the constructors below `node` and work out its length.
    ///
    /// Repeats `Decoder._resolve`: the constructor's changes to the context
    /// come first, then its operands in order, each starting where its base
    /// ends.
    fn resolve(&mut self, node: NodeId, depth: usize) -> Result<(), Stop> {
        if depth > MAX_DEPTH {
            return Err(Stop::invalid("constructors nest too deeply"));
        }
        let constructor = self.constructor(node);
        for change in constructor.context_changes() {
            let value = self.view().eval(change.expression(), Point::Node(node))?;
            self.context = change.apply(self.context, value);
        }

        let start = self.tree[node].offset;
        let mut end = add_offset(start, constructor.min_length())?;
        self.tree
            .reserve_children(node, constructor.operand_count());
        for operand in constructor.operands() {
            let base = match operand.base() {
                None => start,
                Some(earlier) => {
                    let earlier = &self.tree[self.view().child(node, earlier)?];
                    add_offset(earlier.offset, i64::from(earlier.length))?
                }
            };
            let child = self
                .tree
                .make_child(node, add_offset(base, operand.offset())?);
            self.resolve_operand(operand, child, depth)?;
            let child = &self.tree[child];
            end = end.max(add_offset(child.offset, i64::from(child.length))?);
        }
        self.tree[node].length = end.checked_sub(start).ok_or(Stop::Unsupported(
            "a constructor that ends before it starts",
        ))?;
        Ok(())
    }

    /// Give the operand at `child` its constructor, or its length when it has none.
    fn resolve_operand(
        &mut self,
        operand: Operand<'a>,
        child: NodeId,
        depth: usize,
    ) -> Result<(), Stop> {
        if let Some(subtable) = operand.subtable() {
            let offset = self.tree[child].offset as usize;
            let picked = subtable
                .pick(self.data, offset, self.context)
                .ok_or_else(|| self.no_match())?;
            self.tree[child].constructor = Some(picked);
            return self.resolve(child, depth + 1);
        }
        if let Some(symbol) = operand.symbol()
            && !symbol.is_filled()
        {
            self.check_entry(symbol, child)?;
        }
        self.tree[child].length = u32::try_from(operand.min_length())
            .map_err(|_| Stop::Unsupported("an operand of a length no instruction has"))?;
        Ok(())
    }

    /// Refuse the bytes when they pick an entry that the symbol's table leaves out.
    fn check_entry(&self, symbol: Symbol<'a>, child: NodeId) -> Result<(), Stop> {
        let expression = symbol
            .expression()
            .ok_or(Stop::Unsupported("a table symbol with no expression"))?;
        let index = self.view().eval(expression, Point::Node(child))?;
        let in_table = usize::try_from(index)
            .ok()
            .filter(|&index| index < symbol.table_len());
        if in_table.is_some_and(|index| symbol.has_entry(index)) {
            return Ok(());
        }
        Err(Stop::Invalid(format!(
            "{} has no entry {index}",
            symbol.name()
        )))
    }

    fn no_match(&self) -> Stop {
        Stop::Invalid(format!("no constructor matches at {:#x}", self.address))
    }
}
