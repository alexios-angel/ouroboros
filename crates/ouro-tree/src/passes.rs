//! The passes over a tree. Each is one function, in a file of its own.

mod casts;
mod coalesce;
mod convert;
mod library;
mod loops;
mod narrow;
mod negatives;
mod operators;
mod returns;

pub use casts::c_casts;
pub use coalesce::coalesce;
pub use convert::c_convert;
pub use library::c_library;
pub use loops::loops;
pub use narrow::narrow;
pub use negatives::c_negatives;
pub use operators::operators;
