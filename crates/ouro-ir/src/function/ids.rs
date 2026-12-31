//! The numbers that the parts of a function go by.

/// Makes the type of an index into one of the lists of a [`Function`].
macro_rules! index_type {
    ($(#[$doc:meta])* $seen:vis $name:ident) => {
        $(#[$doc])*
        #[derive(Clone, Copy, PartialEq, Eq, Hash, PartialOrd, Ord, Debug)]
        $seen struct $name(pub(crate) u32);

        impl $name {
            pub(crate) const fn new(index: usize) -> Self {
                Self(index as u32)
            }

            /// Its place among all of its kind, for a table beside the function.
            #[must_use]
            pub const fn index(self) -> usize {
                self.0 as usize
            }
        }
    };
}

index_type!(
    /// An operation of a [`Function`]. No other of the function ever has the same.
    pub OpId
);
index_type!(
    /// A value of a [`Function`]. No other of the function ever has the same.
    pub ValueId
);
index_type!(
    /// A block of a [`Function`]. No other of the function ever has the same.
    pub BlockId
);
index_type!(
    /// A region, by its place in [`Function::regions`].
    pub(crate) RegionId
);
index_type!(
    /// A type, by its place in [`Function::widths`].
    pub(crate) TypeId
);
index_type!(
    /// One operand or successor of one operation, by its place in [`Function::uses`].
    pub(crate) UseId
);

impl RegionId {
    /// The function's own region, which holds every other.
    pub(crate) const TOP: Self = Self(0);
}

/// What the type `index` is told by in [`Function::widths`], where a plain
/// integer has its width in bits. Only what is made here has that type.
pub(crate) const INDEX: i32 = -2;

impl ValueId {
    /// What an operand reads once the value it read was erased while still
    /// read: xDSL's `ErasedSSAValue`. Nobody keeps a list of its readers.
    pub(crate) const ERASED: Self = Self(u32::MAX);
}
