//! Step one: pick the constructors of an instruction.

use super::eval::{Point, add_offset};
use super::handles::table_index;
use super::node::{NodeId, Tree};
use super::{Instruction, MAX_DEPTH, Stop, View};
use crate::Number;
use crate::context::Context;
use crate::evidence::{Evidence, Reads};
use crate::image::{
    Constructor, ConstructorId, ContextChange, ExpressionId, Image, Operand, Place, Subtable,
    Symbol,
};

/// An instruction while its tree is being made.
pub(super) struct Resolver<'a> {
    image: &'a Image,
    data: &'a [u8],
    address: u64,
    pub next_address: Number,
    pub context: Context,
    pub tree: Tree,
    pub pending: Vec<Pending<'a>>,
    /// Where to note what the picks look at, for one who asks.
    pub seen: Option<&'a mut Evidence>,
}

/// A change for code elsewhere. Where that code is shows when the handles are made.
pub(super) struct Pending<'a> {
    /// The constructor that makes the change.
    pub node: NodeId,
    pub place: Place<'a>,
    pub mask: Context,
    /// What the bits of the mask were when the change was met.
    pub value: Context,
}

impl<'a> Resolver<'a> {
    pub fn new(image: &'a Image, data: &'a [u8], address: u64, context: Context) -> Self {
        Self {
            image,
            data,
            address,
            next_address: Number::from(address),
            context,
            tree: Tree::new(),
            pending: Vec::new(),
            seen: None,
        }
    }

    /// Decode the instruction.
    pub fn decode(mut self) -> Result<Instruction, Stop> {
        let root = self.resolve_root()?;
        let length = self.tree[root].length;
        if length == 0 || length as usize > self.data.len() {
            return Err(Stop::Invalid(format!(
                "instruction at {:#x} runs past the available bytes",
                self.address
            )));
        }
        self.next_address = Number::from(self.address) + Number::from(length);
        self.fill_handles(root)?;
        let commits = self.commits()?;
        Ok(Instruction {
            tree: self.tree,
            length,
            context: self.context,
            commits,
        })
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
        self.tree[Tree::ROOT].constructor = Some(self.pick(self.image.root(), 0)?);
        self.resolve(Tree::ROOT, 0)?;
        Ok(Tree::ROOT)
    }

    /// The constructor a table picks for the bytes from `offset` on.
    fn pick(&mut self, table: Subtable<'_>, offset: u32) -> Result<ConstructorId, Stop> {
        let seen = self.seen.as_deref_mut();
        table
            .pick((self.data, offset as usize), self.context, seen)
            .ok_or_else(|| self.no_match())
    }

    /// Pick the constructors below `node` and work out its length.
    ///
    /// The constructor's changes to the context come first, then its operands in order, each starting where its base
    /// ends.
    fn resolve(&mut self, node: NodeId, depth: usize) -> Result<(), Stop> {
        if depth > MAX_DEPTH {
            return Err(Stop::invalid("constructors nest too deeply"));
        }
        let constructor = self.constructor(node);
        self.note_changes(constructor, node);
        for change in constructor.context_changes() {
            self.change_context(change, node)?;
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
        self.tree[node].length = end
            .checked_sub(start)
            .ok_or(Stop::Damaged("a constructor that ends before it starts"))?;
        Ok(())
    }

    /// Note what a constructor sets the context from, for one who asks.
    fn note_changes(&mut self, constructor: Constructor<'_>, node: NodeId) {
        if self.seen.is_none() {
            return;
        }
        let changes = constructor
            .context_changes()
            .filter_map(|change| match change {
                ContextChange::Set {
                    mask, expression, ..
                } => Some((mask, self.reads(expression, node))),
                ContextChange::Commit { .. } => None,
            });
        let changes: Vec<_> = changes.collect();
        if let Some(seen) = &mut self.seen {
            seen.change(&changes);
        }
    }

    fn change_context(&mut self, change: ContextChange<'a>, node: NodeId) -> Result<(), Stop> {
        match change {
            ContextChange::Set {
                mask,
                shift,
                expression,
            } => {
                let value = self.view().eval(expression, Point::Node(node))?;
                // Only bits under the mask are kept, so those a shift loses do not matter.
                self.context = self.context.with(mask, Context((value << shift) as u128));
            }
            ContextChange::Commit { mask, place } => self.pending.push(Pending {
                node,
                place,
                mask,
                value: self.context.under(mask),
            }),
        }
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
            let picked = self.pick(subtable, self.tree[child].offset)?;
            self.tree[child].constructor = Some(picked);
            return self.resolve(child, depth + 1);
        }
        if let Some(symbol) = operand.symbol()
            && !symbol.is_filled()
        {
            self.check_entry(symbol, child)?;
        }
        self.tree[child].length = u32::try_from(operand.min_length())
            .map_err(|_| Stop::Damaged("an operand of a length no instruction has"))?;
        Ok(())
    }

    /// What an expression at `node` looks at.
    fn reads(&self, expression: ExpressionId, node: NodeId) -> Reads {
        let steps = self.view().steps_to(expression, Point::Node(node));
        steps.map_or(Reads::anything(), |steps| steps.reads)
    }

    /// Refuse the bytes when they pick an entry that the symbol's table leaves out.
    fn check_entry(&mut self, symbol: Symbol<'a>, child: NodeId) -> Result<(), Stop> {
        let expression = symbol
            .expression()
            .ok_or(Stop::Damaged("a table symbol with no expression"))?;
        if self.seen.is_some() {
            let reads = self.reads(expression, child);
            self.seen.iter_mut().for_each(|seen| seen.read(reads));
        }
        let value = self.view().eval(expression, Point::Node(child))?;
        if symbol.has_entry(table_index(symbol, value)?) {
            return Ok(());
        }
        Err(Stop::no_entry(symbol, value))
    }

    fn no_match(&self) -> Stop {
        Stop::Invalid(format!("no constructor matches at {:#x}", self.address))
    }
}
