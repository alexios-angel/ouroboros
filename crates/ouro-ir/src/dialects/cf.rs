//! Branches between blocks.

dialect! {
    /// MLIR's `cf`: branches that hand values to the blocks they lead to.
    Cf {
        /// Go to one block, handing it its arguments.
        Branch = "cf.br" ("*handed") -> (), Ends;
        /// Go to one of two blocks by a condition. `handed` is how many
        /// values each gets.
        CondBranch { handed as "operandSegmentSizes": [u32; 2] }
            = "cf.cond_br" ("cond", "*handed") -> (), Ends;
        /// Go to one of several blocks by a number, or to a default, the
        /// first. `cases` are the numbers of the others, read with their
        /// sign, and `handed` is how many values each block gets, the
        /// default too. Structuring makes every branch of its own one of
        /// these.
        Switch { handed as "case_operand_segments": Vec<u32>, cases as "case_values": Vec<i64> }
            = "cf.switch" ("flag", "*handed") -> (), Ends;
    }
}
