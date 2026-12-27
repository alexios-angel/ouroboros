"""The languages `ouro` reads and writes, and their versions, as data.

A `Target` is a language and one version of it. Whoever prints code is given
one and asks it `at_least(...)` at the few places where a version changes how
something is spelled; nothing else in the program compares version text.
"""

from __future__ import annotations

from dataclasses import dataclass

# The words of each language that nothing in a program may be called, and in C those that
# its headers or the listing already give a meaning.
_C = (
    "auto break case char const continue default do double else enum extern float for goto"
    " if inline int long register restrict return short signed sizeof static struct switch"
    " typedef union unsigned void volatile while bool true false NULL code"
    " int8_t int16_t int32_t int64_t uint8_t uint16_t uint32_t uint64_t size_t ssize_t"
    " intptr_t uintptr_t ptrdiff_t float32_t float64_t"
)
_CXX = (
    "alignas alignof and and_eq asm bitand bitor catch char16_t char32_t char8_t class"
    " co_await co_return co_yield compl concept const_cast consteval constexpr constinit"
    " decltype delete dynamic_cast explicit export friend mutable namespace new noexcept not"
    " not_eq nullptr operator or or_eq private protected public reinterpret_cast requires"
    " static_assert static_cast template this thread_local throw try typeid typename using"
    " virtual wchar_t xor xor_eq"
)
_JAVA = (
    "_ abstract assert boolean break byte case catch char class const continue default do"
    " double else enum extends false final finally float for goto if implements import"
    " instanceof int interface long native new null package private protected public return"
    " short static strictfp super switch synchronized this throw throws transient true try"
    " void volatile while"
)
_RUST = (
    "Self abstract as async await become box break const continue crate do dyn else enum"
    " extern false final fn for gen if impl in let loop macro match mod move mut override"
    " priv pub ref return self static struct super trait true try type typeof unsafe unsized"
    " use virtual where while yield"
)


@dataclass(frozen=True, slots=True)
class Language:
    name: str
    # Oldest first.
    versions: tuple[str, ...]
    # The version meant when none is asked for.
    default: str

    # Other things people call it.
    spellings: tuple[str, ...] = ()
    # What its version names start with, when that is not its own name.
    prefix: str = ""
    # The words that no name may be.
    words: frozenset[str] = frozenset()
    # The signs that a name may have beside letters and digits.
    signs: str = "_"

    def fitting(self, name: str) -> str:
        """A name as the language can write it: the one the program gives, with `_` for each
        sign it may not have, and one after it where the language has the word for itself. A
        sign beyond ASCII may not even show: it is written as its number."""
        if not (name.isascii() and name.isidentifier()):
            fits = {char for char in name if char.isalnum() or char in self.signs}
            other = {char: "_" if char.isascii() else f"u{ord(char):04x}" for char in name}
            name = "".join(char if char in fits else other[char] for char in name)
            name = f"_{name}" if name[:1].isdigit() else name
        return f"{name}_" if name in self.words else name


LANGUAGES: dict[str, Language] = {
    language.name: language
    for language in (
        Language("c", ("c99", "c11", "c17", "c23"), "c11", words=frozenset(_C.split())),
        Language(
            "c++",
            ("c++11", "c++14", "c++17", "c++20", "c++23"),
            "c++17",
            ("cpp", "cxx"),
            words=frozenset(f"{_C} {_CXX}".split()),
        ),
        Language(
            "rust",
            ("2015", "2018", "2021", "2024"),
            "2024",
            ("rs",),
            words=frozenset(_RUST.split()),
        ),
        Language("java", ("8", "11", "17", "21"), "17", words=frozenset(_JAVA.split()), signs="_$"),
        Language("python", ("3.8", "3.9", "3.10", "3.11", "3.12", "3.13", "3.14"), "3.12", ("py",)),
        Language(
            "javascript",
            ("es5", "es2015", "es2016", "es2017", "es2018", "es2019", "es2020", "es2021", "es2022"),
            "es2022",
            ("js", "ecmascript", "es"),
            "es",
        ),
    )
}


def _version(language: Language, wanted: str) -> str:
    """The version of `language` that `wanted` names, however it is written."""
    if not wanted:
        return language.default
    for version in language.versions:
        if wanted in (version, version.removeprefix(language.prefix or language.name)):
            return version
    known = ", ".join(language.versions)
    raise ValueError(f"{language.name} has no version {wanted!r}; it has {known}")


@dataclass(frozen=True, slots=True)
class Target:
    """A language and a version of it, as something to print code for."""

    language: str
    version: str

    @classmethod
    def of(cls, language: str, version: str = "") -> Target:
        return cls(language, _version(LANGUAGES[language], version.lower()))

    @classmethod
    def parse(cls, text: str) -> Target:
        """`rust`, `rust:2021`, `c23`, `c++20`, `cpp:20`, `java:17`, `python:3.12`."""
        text = text.strip().lower()
        spelled = [
            (spelling, language)
            for language in LANGUAGES.values()
            for spelling in (language.name, *language.spellings)
        ]
        # The longest name first, so that `c++20` is not read as C.
        for spelling, language in sorted(spelled, key=lambda pair: -len(pair[0])):
            rest = text.removeprefix(spelling)
            if rest != text or text == spelling:
                rest = rest.lstrip(":")
                # `c23` is the language `c` and then `23`; `c:c23` names the version whole.
                try:
                    return cls(language.name, _version(language, rest))
                except ValueError:
                    if text.startswith(spelling + ":") or spelling == text:
                        raise
        known = ", ".join(LANGUAGES)
        raise ValueError(f"{text!r} is not a language ouro knows; it knows {known}")

    def at_least(self, version: str) -> bool:
        """Whether this version is `version` or a later one."""
        versions = LANGUAGES[self.language].versions
        return versions.index(self.version) >= versions.index(
            _version(LANGUAGES[self.language], version)
        )

    def __str__(self) -> str:
        return f"{self.language}:{self.version}"
