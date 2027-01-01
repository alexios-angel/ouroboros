//! Which functions never come back to where they are called, and which give
//! nothing when they do.

use std::fmt::{self, Write};

use cpp_demangle::{BorrowedSymbol, DemangleOptions, ParseOptions};

/// Functions of the systems' libraries, by the names linkers have for them, in
/// order.
#[rustfmt::skip]
const BY_SYMBOL: &[&str] = &[
    "ExitProcess", "ExitThread", "FatalExit", "RaiseFailFastException", "TerminateProcess",
    "_CxxThrowException", "_Exit", "_Unwind_Resume", "__assert_fail", "__assert_rtn",
    "__chk_fail", "__cxa_bad_cast", "__cxa_bad_typeid", "__cxa_deleted_virtual",
    "__cxa_pure_virtual", "__cxa_rethrow", "__cxa_throw", "__cxa_throw_bad_array_new_length",
    "__fastfail", "__fortify_fail", "__libc_fatal", "__libc_start_main", "__longjmp_chk",
    "__stack_chk_fail", "_exit", "_invoke_watson", "abort", "err", "errx", "exit", "longjmp",
    "pthread_exit", "quick_exit", "siglongjmp", "verr", "verrx",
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
    "std::__1::__libcpp_verbose_abort", "std::__glibcxx_assert_fail",
    "std::panicking::begin_panic", "std::panicking::begin_panic_handler",
    "std::panicking::rust_panic_with_hook", "std::process::abort", "std::process::exit",
    "std::rethrow_exception", "std::rt::begin_panic", "std::sys::pal::unix::abort_internal",
    "std::terminate", "std::unexpected",
];

/// How the names begin of the functions with which libstdc++ and libc++ throw:
/// they have one for each kind of exception.
const THROWS: [&str; 2] = ["std::__throw_", "std::__1::__throw_"];

/// How many letters a name may have. The longest one of the lists that a real
/// program had was 542 letters long, with the types it was made for.
const MOST: usize = 1 << 14;

/// How deep the parts of a C++ symbol may be inside each other. Those of the
/// lists are 16 deep at most, and each level can take five times as long as the
/// one around it.
const DEEPEST: u32 = 32;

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

/// Whether C++ calls a function to make an object or to destroy one, by its
/// symbol. C++ has such a one give nothing back.
#[must_use]
pub fn is_for_an_object(symbol: &str) -> bool {
    let Some(name) = in_source(symbol).map(|name| without_generics(&name)) else {
        return false;
    };
    let Some((class, own)) = name.rsplit_once("::") else {
        return false;
    };
    // A function may have the name of the space it is in. The symbol says which
    // of them makes an object.
    let makes = || {
        ["C1E", "C1I", "C2E", "C2I"]
            .iter()
            .any(|one| symbol.contains(one))
    };
    let class = class.rsplit("::").next();
    own.strip_prefix('~').or_else(|| makes().then_some(own)) == class
}

/// The name that a function has in its source, read out of the symbol which a
/// compiler of C++ or Rust made of it. None for any other symbol, and for a
/// name of more than [`MOST`] letters or [`DEEPEST`] levels.
fn in_source(symbol: &str) -> Option<String> {
    if let Some(symbol) = symbol.strip_prefix('?') {
        // Microsoft's `?terminate@std@@YAXXZ`. What the lists have has no types
        // in its name, so that nothing else has to be understood.
        let (name, _) = symbol.split_once("@@")?;
        return Some(name.rsplit('@').collect::<Vec<_>>().join("::"));
    }
    let mut name = Name(String::new());
    if let Ok(found) = rustc_demangle::try_demangle(symbol) {
        // Without the hash at its end.
        write!(name, "{found:#}").ok()?;
    } else {
        // What follows it is the version of the library that has it.
        let depth = ParseOptions::default().recursion_limit(DEEPEST);
        let (found, _) = BorrowedSymbol::with_tail_and_options(symbol.as_bytes(), &depth).ok()?;
        let options = DemangleOptions::new().no_params().no_return_type();
        found.structured_demangle(&mut name, &options).ok()?;
    }
    Some(name.0)
}

/// A name that is being read. It takes no more than [`MOST`] letters: in a
/// symbol each type can hold the one before it many times, and a few hundred
/// letters are enough for a name that no memory has room for.
struct Name(String);

impl Write for Name {
    fn write_str(&mut self, part: &str) -> fmt::Result {
        if self.0.len() + part.len() > MOST {
            return Err(fmt::Error);
        }
        self.0.push_str(part);
        Ok(())
    }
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
            "_ZNSt3__120__throw_system_errorB9nie220108ENS_10error_codeEPKc",
            "_ZNSt3__122__libcpp_verbose_abortEPKcz",
            "_ZSt21__glibcxx_assert_failPKciS0_S0_",
            "__cxa_throw_bad_array_new_length",
            "_ZN4core9panicking5panic17h0123456789abcdefE",
            "_RINvNtCs1234_4core9panicking13assert_failedjjE",
            "?rethrow_exception@std@@YAXVexception_ptr@1@@Z",
        ] {
            assert!(never_returns(symbol), "{symbol}");
        }
    }

    #[test]
    fn what_makes_or_destroys_an_object_is_known_by_its_symbol() {
        for symbol in [
            "_ZNSt6localeC1Ev",
            "_ZNSt6localeC2ERKS_",
            "_ZNSt6localeD1Ev@GLIBCXX_3.4",
            "_ZNSt7__cxx1112basic_stringIcSt11char_traitsIcESaIcEED1Ev",
            "_ZNSt10shared_ptrIiEC1IivEEPT_",
        ] {
            assert!(is_for_an_object(symbol), "{symbol}");
        }
        // `locale::classic`, `f::f` of a space `f`, `free`, and `memchr::memchr` of Rust.
        for symbol in [
            "_ZNSt6locale7classicEv",
            "_ZN1f1fEv",
            "free",
            "_ZN6memchr6memchr17h0123456789abcdefE",
        ] {
            assert!(!is_for_an_object(symbol), "{symbol}");
        }
    }

    #[test]
    fn a_name_with_long_types_is_known() {
        let types = "h".repeat(1000);
        let symbol = format!("_RINvNtCs1234_4core9panicking13assert_failedT{types}EE");
        assert!(never_returns(&symbol));
    }

    #[test]
    fn a_name_without_an_end_is_not_read() {
        // f<A, B<A, A, ...>, B<B<A, A, ...>, ...>, ...>, each with 32 of the one
        // before.
        let holds = |part: &str| format!("I{}E", part.repeat(32));
        let more: Vec<_> = (2..10)
            .map(|number| format!("S1_{}", holds(&format!("S{number}_"))))
            .collect();
        let types = format!("_Z1fI1A1B{}{}Evv", holds("S0_"), more.concat());
        let parts = format!("_ZN{}17h0123456789abcdefE", "1a".repeat(MOST));
        // f(int ****...)
        let deep = format!("_Z1f{}i", "P".repeat(40));
        for symbol in [types, parts, deep] {
            assert_eq!(in_source(&symbol), None);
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
