//! The passes over a tree. Each is one function, in a file of its own.

mod branches;
mod casts;
mod coalesce;
mod convert;
mod copies;
mod guards;
mod library;
mod loops;
mod narrow;
mod negatives;
mod operators;
mod pointers;
mod returns;

pub use branches::branches;
pub use casts::c_casts;
pub use coalesce::coalesce;
pub use convert::c_convert;
pub use copies::copies;
pub use guards::guards;
pub use library::c_library;
pub use loops::loops;
pub use narrow::narrow;
pub use negatives::c_negatives;
pub use operators::operators;
pub use pointers::pointers;
pub use returns::returns;
