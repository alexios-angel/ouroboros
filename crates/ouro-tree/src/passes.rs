//! The passes over a tree. Each is one function, in a file of its own.

mod coalesce;
mod convert;
mod library;
mod narrow;

pub use coalesce::coalesce;
pub use convert::c_convert;
pub use library::c_library;
pub use narrow::narrow;
