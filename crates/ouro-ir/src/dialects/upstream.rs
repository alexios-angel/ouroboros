//! The few operations of other dialects of MLIR that are used here.

use ouro_core::number::Number;

dialect! {
    /// What structuring takes from MLIR's `arith`, `ub` and `func`.
    Upstream {
        /// A number that structuring made for itself.
        Constant { value: Number } = "arith.constant" () -> ("result"), Computes;
        /// The low bits of a number.
        TruncI = "arith.trunci" ("input") -> ("result"), Computes;
        /// Exclusive or.
        XOrI = "arith.xori" ("lhs", "rhs") -> ("result"), Computes;
        /// A number as an index, for `scf.index_switch`.
        IndexCast = "arith.index_castui" ("input") -> ("result"), Computes;
        /// A value of a way that is never taken.
        Poison = "ub.poison" () -> ("result"), Computes;
        /// The end of a block nothing can reach, after a loop that nothing leaves.
        Return = "func.return" ("*values") -> (), Ends;
    }
}
