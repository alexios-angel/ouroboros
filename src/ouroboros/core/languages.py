"""The languages `ouro` reads and writes, and their versions, as data.

A `Target` is a language and one version of it. Whoever prints code is given
one and asks it `at_least(...)` at the few places where a version changes how
something is spelled; nothing else in the program compares version text.
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class Language:
    name: str
    # Oldest first.
    versions: tuple[str, ...]
    # The version meant when none is asked for.
    default: str
    # The emitter plugin that prints it; None while there is none.
    emitter: str | None = None
    # Other things people call it.
    spellings: tuple[str, ...] = ()
    # What its version names start with, when that is not its own name.
    prefix: str = ""


LANGUAGES: dict[str, Language] = {
    language.name: language
    for language in (
        Language("c", ("c99", "c11", "c17", "c23"), "c11", "c"),
        Language(
            "c++", ("c++11", "c++14", "c++17", "c++20", "c++23"), "c++17", "c++", ("cpp", "cxx")
        ),
        Language("rust", ("2015", "2018", "2021", "2024"), "2024", "rust", ("rs",)),
        Language("java", ("8", "11", "17", "21"), "17", "java"),
        Language(
            "python",
            ("3.8", "3.9", "3.10", "3.11", "3.12", "3.13", "3.14"),
            "3.12",
            "python",
            ("py",),
        ),
        Language(
            "javascript",
            ("es5", "es2015", "es2016", "es2017", "es2018", "es2019", "es2020", "es2021", "es2022"),
            "es2022",
            "javascript",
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
