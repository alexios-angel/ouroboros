//! Control flow made of regions.

dialect! {
    /// MLIR's `scf`: control flow that holds what it runs.
    Scf {
        /// One of two regions is run, by a condition.
        If = "scf.if" ("cond") -> ("*results"), Acts;
        /// A loop. Its first region says whether to go round again, and its
        /// second is run before each further round.
        While = "scf.while" ("*begin") -> ("*results"), Acts;
        /// One of several regions is run, by a number. The first is the default.
        IndexSwitch { cases: Vec<i64> } = "scf.index_switch" ("arg") -> ("*results"), Acts;
        /// The end of a region, giving the values the region makes.
        Yield = "scf.yield" ("*values") -> (), Ends;
        /// The end of a loop's first region, saying whether it goes round
        /// again and with what.
        Condition = "scf.condition" ("cond", "*values") -> (), Ends;
    }
}
