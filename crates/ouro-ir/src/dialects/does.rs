//! What an operation does, in one word.

/// What an operation does besides making its results.
#[derive(Clone, Copy, PartialEq, Eq, Hash, Debug)]
pub enum Does {
    /// Nothing: it is dead once nothing reads its results.
    Computes,
    /// Something, so it stays when nothing reads its results.
    Acts,
    /// It ends a block.
    Ends,
}

impl Does {
    /// The one word for it.
    #[must_use]
    pub const fn name(self) -> &'static str {
        match self {
            Self::Computes => "computes",
            Self::Acts => "acts",
            Self::Ends => "ends",
        }
    }
}
