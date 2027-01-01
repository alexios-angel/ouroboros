//! Which functions never come back to where they are called.

use cpp_demangle::{BorrowedSymbol, DemangleOptions};

/// Functions of the systems' libraries, by the names linkers have for them, in
/// order.
#[rustfmt::skip]
const BY_SYMBOL: &[&str] = &[
    "ExitProcess", "ExitThread", "FatalExit", "RaiseFailFastException", "TerminateProcess",
    "_CxxThrowException", "_Exit", "_Unwind_Resume", "__assert_fail", "__assert_rtn",
    "__chk_fail", "__cxa_rethrow", "__cxa_throw", "__fastfail", "__fortify_fail", "__libc_fatal",
    "__libc_start_main", "__longjmp_chk", "__stack_chk_fail", "_exit", "_invoke_watson", "abort",
    "err", "errx", "exit", "longjmp", "pthread_exit", "quick_exit", "siglongjmp", "verr", "verrx",
];

/// Functions of the libraries of C++ and Rust, by the names their sources have,
/// in order.
#[rustfmt::skip]
const BY_NAME: &[&str] = &[
    "alloc::alloc::handle_alloc_error", "alloc::raw_vec::capacity_overflow",
    "alloc::raw_vec::handle_error", "core::cell::panic_already_borrowed",
    "core::cell::panic_already_mutably_borrowed", "core::option::expect_failed",
    "core::option::unwrap_failed", "core::panicking::assert_failed",
    "core::panicking::assert_failed_inner", "core::panicking::panic",
    "core::panicking::panic_bounds_check", "core::panicking::panic_cannot_unwind",
    "core::panicking::panic_explicit", "core::panicking::panic_fmt",
    "core::panicking::panic_in_cleanup", "core::panicking::panic_misaligned_pointer_dereference",
    "core::panicking::panic_nounwind", "core::panicking::panic_nounwind_fmt",
    "core::result::unwrap_failed", "core::slice::index::slice_end_index_len_fail",
    "core::slice::index::slice_index_fail", "core::slice::index::slice_index_order_fail",
    "core::slice::index::slice_start_index_len_fail", "core::str::slice_error_fail",
    "std::panicking::begin_panic", "std::panicking::begin_panic_handler",
    "std::panicking::rust_panic_with_hook", "std::process::abort", "std::process::exit",
    "std::rethrow_exception", "std::rt::begin_panic", "std::sys::pal::unix::abort_internal",
    "std::terminate", "std::unexpected",
];

/// How the names begin of the functions with which libstdc++ and libc++ throw:
/// they have one for each kind of exception.
const THROWS: [&str; 2] = ["std::__throw_", "std::__1::__throw_"];

/// Whether a function of a library is known never to return, by the name a
/// linker has for it.
#[must_use]
pub fn never_returns(symbol: &str) -> bool {
    if BY_SYMBOL.binary_search(&symbol).is_ok() {
        return true;
    }
    let Some(name) = in_source(symbol).map(|name| without_generics(&name)) else {
        return false;
    };
    BY_NAME.binary_search(&&*name).is_ok() || THROWS.iter().any(|start| name.starts_with(start))
}

/// The name that a function has in its source, read out of the symbol which a
/// compiler of C++ or Rust made of it. None for any other symbol.
fn in_source(symbol: &str) -> Option<String> {
    if let Some(symbol) = symbol.strip_prefix('?') {
        // Microsoft's `?terminate@std@@YAXXZ`. What the lists have has no types
        // in its name, so that nothing else has to be understood.
        let (name, _) = symbol.split_once("@@")?;
        return Some(name.rsplit('@').collect::<Vec<_>>().join("::"));
    }
    if let Ok(name) = rustc_demangle::try_demangle(symbol) {
        // Without the hash at its end.
        return Some(format!("{name:#}"));
    }
    // What follows it is the version of the library that has it.
    let (name, _) = BorrowedSymbol::with_tail(symbol.as_bytes()).ok()?;
    let options = DemangleOptions::new().no_params().no_return_type();
    name.demangle_with_options(&options).ok()
}

/// A name without the types it is made for: `Option<T>::unwrap` is
/// `Option::unwrap`.
fn without_generics(name: &str) -> String {
    let mut depth = 0;
    let is_outside = |letter: &char| {
        let is_outside = depth == 0 && *letter != '<';
        depth += i32::from(*letter == '<') - i32::from(*letter == '>');
        is_outside
    };
    let kept: String = name.chars().filter(is_outside).collect();
    kept.strip_suffix("::").map(str::to_owned).unwrap_or(kept)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn the_lists_are_in_order() {
        assert!(BY_SYMBOL.is_sorted() && BY_NAME.is_sorted());
    }

    #[test]
    fn a_function_that_never_returns_is_known_by_its_symbol() {
        for symbol in [
            "exit",
            "_ZSt9terminatev",
            "_ZSt17__throw_bad_allocv@GLIBCXX_3.4",
            "_ZNSt3__120__throw_length_errorB8ne180100EPKc",
            "_ZN4core9panicking5panic17h0123456789abcdefE",
            "_RINvNtCs1234_4core9panicking13assert_failedjjE",
            "?rethrow_exception@std@@YAXVexception_ptr@1@@Z",
        ] {
            assert!(never_returns(symbol), "{symbol}");
        }
    }

    #[test]
    fn what_a_function_of_microsoft_takes_is_not_read() {
        // A pointer to a pointer to ..., and functions that take the one before.
        let deep = format!("?f@@YAX{}H@Z", "PA".repeat(1 << 20));
        let more: Vec<_> = (0..9)
            .map(|number| format!("P6AX{}@Z", number.to_string().repeat(32)))
            .collect();
        for symbol in [deep, format!("?f@@YAXP6AXH@Z{}@Z", more.concat())] {
            assert!(!never_returns(&symbol));
        }
    }

    #[test]
    fn any_other_function_may_return() {
        for symbol in [
            "",
            "exits",
            "main",
            "_Z",
            "_ZNKSt5ctypeIcE8do_widenEc",
            "_ZN4core3fmt5write17h0123456789abcdefE",
            "?terminate@@YAXXZ",
        ] {
            assert!(!never_returns(symbol), "{symbol}");
        }
    }

    #[test]
    fn a_name_is_read_without_the_types_it_is_made_for() {
        assert_eq!(without_generics("a::b::<c<d>, e>"), "a::b");
        assert_eq!(without_generics("a<b>::c"), "a::c");
    }
}
