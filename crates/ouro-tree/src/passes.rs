//! The passes over a tree. Each is one function, in a file of its own.

mod library;
mod narrow;

pub use library::c_library;
pub use narrow::narrow;
