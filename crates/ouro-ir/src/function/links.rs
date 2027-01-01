//! Who reads a value, and what leads to a block: lists that go through the operands and
//! the successors of the operations.

use super::parts::Slots;
use super::{BlockId, Def, Function, OpId, Use, UseId, ValueId};

/// Put `slot` at the head of a list: `IRWithUses.add_use`.
pub(super) fn add_use(head: &mut Option<UseId>, uses: &mut [Use], slot: UseId) {
    let first = *head;
    uses[slot.index()].next = first;
    uses[slot.index()].prev = None;
    if let Some(first) = first {
        uses[first.index()].prev = Some(slot);
    }
    *head = Some(slot);
}

/// Take `slot` out of a list: `IRWithUses.remove_use`.
pub(super) fn remove_use(head: &mut Option<UseId>, uses: &mut [Use], slot: UseId) {
    let Use { prev, next, .. } = uses[slot.index()];
    if let Some(prev) = prev {
        uses[prev.index()].next = next;
    }
    if let Some(next) = next {
        uses[next.index()].prev = prev;
    }
    if prev.is_none() {
        *head = next;
    }
    uses[slot.index()].prev = None;
    uses[slot.index()].next = None;
}

impl Function {
    /// Links for so many operands, or successors, of an operation.
    pub(super) fn new_uses(&mut self, op: OpId, count: usize) -> Slots {
        let first = UseId::new(self.uses.len()).0;
        let count = count as u32;
        self.uses.extend((0..count).map(|index| Use {
            op,
            index,
            prev: None,
            next: None,
        }));
        Slots { first, count }
    }

    /// Have an operation be the newest reader of each of these values, the first first.
    /// Gives the links for that: none as long as nobody notes them.
    pub(super) fn read_all(&mut self, op: OpId, values: &[ValueId]) -> Slots {
        if !self.knows_readers {
            return Slots::default();
        }
        let slots = self.new_uses(op, values.len());
        for (value, slot) in values.iter().zip(slots.iter()) {
            self.read(*value, slot);
        }
        slots
    }

    /// Note who reads each value, where that was not done so far: of these operations
    /// those that are in a block, each as the newest reader.
    pub(crate) fn note_readers(&mut self, ops: impl Iterator<Item = OpId>) {
        self.knows_readers = true;
        for op in ops {
            if self.is_in_a_block(op) {
                let operands = std::mem::take(&mut self[op].operands);
                self[op].operand_uses = self.read_all(op, &operands);
                self[op].operands = operands;
            }
        }
    }

    /// `value.add_use(use)`.
    pub(super) fn read(&mut self, value: ValueId, slot: UseId) {
        if value == ValueId::ERASED {
            self.erased_reads += 1;
            return;
        }
        let held = &mut self.values[value.index()];
        add_use(&mut held.first_use, &mut self.uses, slot);
        self.due.narrow |= matches!(held.def, Def::Argument { .. });
    }

    /// `value.remove_use(use)`.
    pub(super) fn unread(&mut self, value: ValueId, slot: UseId) {
        if value == ValueId::ERASED {
            self.erased_reads -= 1;
            return;
        }
        let held = &mut self.values[value.index()];
        remove_use(&mut held.first_use, &mut self.uses, slot);
        match held.def {
            Def::Argument { .. } => self.due.narrow = true,
            Def::Result { op, .. } if held.first_use.is_none() => return self.may_be_dead(op),
            Def::Result { .. } => {}
        }
        self.may_be_unwanted(value);
    }

    /// The link that is operand `index` of `op`, when it has that many.
    pub(crate) fn operand_slot(&self, op: OpId, index: usize) -> Option<UseId> {
        self[op].operand_uses.at(index)
    }

    /// The link that is successor `index` of `op`, when it has that many.
    pub(crate) fn successor_slot(&self, op: OpId, index: usize) -> Option<UseId> {
        self[op].successor_uses.at(index)
    }

    /// How many links there are: one for each operand and each successor.
    pub(crate) fn slot_count(&self) -> usize {
        self.uses.len()
    }

    /// Say who reads a value, in their order. Only for building a written
    /// function up.
    pub(crate) fn set_readers(&mut self, value: ValueId, readers: &[UseId]) {
        self[value].first_use = self.chain(readers);
    }

    /// Say which branches lead to a block, in their order. Only for building
    /// a written function up.
    pub(crate) fn set_branches(&mut self, block: BlockId, branches: &[UseId]) {
        self[block].first_use = self.chain(branches);
    }

    /// Make one list of these links, and give its head.
    fn chain(&mut self, slots: &[UseId]) -> Option<UseId> {
        let mut before = None;
        for slot in slots {
            self[*slot].prev = before;
            self[*slot].next = None;
            if let Some(before) = before {
                self[before].next = Some(*slot);
            }
            before = Some(*slot);
        }
        slots.first().copied()
    }
}
