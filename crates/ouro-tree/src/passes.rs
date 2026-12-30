//! The passes over a tree. Each is one function, in a file of its own.

mod casts;
mod coalesce;
mod convert;
mod library;
mod narrow;
mod operators;

pub use casts::c_casts;
pub use coalesce::coalesce;
pub use convert::c_convert;
pub use library::c_library;
pub use narrow::narrow;
pub use operators::operators;
