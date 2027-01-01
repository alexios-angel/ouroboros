"""Small programs in C, written anew from their source or from what gcc makes of it: gcc takes
what is written, and it prints what the program as it was printed."""

import subprocess
from pathlib import Path

import pytest
from tests.unit.test_c_frontend import needs_gcc
from tests.unit.test_c_source import needs_clang

from ouroboros.__main__ import main

HEAD = "".join(
    f"#include <{name}.h>\n" for name in ("signal", "stdarg", "stdio", "stdlib", "string")
)
PROGRAMS = {
    "names in the letters of any language": """
        struct größer { int 高さ; }; static int λ(struct größer *ж) { return ж->高さ * 2; }
        int main(void) { struct größer é２ = {21}; printf("%d ü", λ(&é２)); return 0; }""",
    "names that differ in what does not show": """
        int a\u200b = 3, a\u200c = 4;
        int main(void) { printf("%d", a\u200b * 10 + a\u200c); return 0; }""",
    "the address of a function handed to one that is called through a pointer": """
        typedef long (*F)(); static long one(F a, long b) { return b + 1; }
        static long run(F a, F b, long n) { return b(a, n) - a(0, n) * 2; }
        int main(void) { F t[1] = {(F)run}; printf("%ld", t[0](one, one, 20L)); return 0; }""",
    "an array as long as a variable says": """
        int wide = 3;
        static int f(int n) {
            int sum = 0;
            for (int i = 1; i < n; i++) {
                int a[(i + n * 2) % 5 + wide], *p = a; char b[n - 1];
                for (int k = 0; k < 3; k++) a[k] = i * k;
                strcpy(b, "abc"); sum += p[2] + sizeof a + sizeof(b) + b[1];
            }
            return sum;
        }
        int main(void) { printf("%d", f(9)); return 0; }""",
    "an array that stays as long as it was": """
        int main(int argc, char **argv) {
            int n = argc + 6; long a[n]; memset(a, 1, sizeof a); n = 2;
            printf("%zu %ld", sizeof a / sizeof *a, a[6]); return 0; }""",
    "arguments that vary": """
        static double all(const char *how, ...) {
            va_list at, copy; double sum = 0; va_start(at, how); va_copy(copy, at);
            for (; *how; how++)
                if (*how == 'd') sum += va_arg(at, int);
                else if (*how == 'f') sum += va_arg(at, double);
                else sum += va_arg(at, char *)[1];
            sum = sum * 1000 + va_arg(copy, int); va_end(copy); va_end(at); return sum; }
        static int none(int n, ...) { return n; }
        int main(void) {
            printf("%.2f %d", all("dfsd", -5, 2.5f, "AB", 'x'), none(4)); return 0; }""",
    "arguments that vary handed on to the library": """
        static void inner(const char *how, va_list at) { vprintf(how, at); }
        static void say(const char *how, ...) {
            va_list at; va_start(at, how); inner(how, at); va_end(at); }
        int main(void) { say("%s %d %.1f %c", "text", 7, 0.5, 'q'); return 0; }""",
}


# Read from what gcc makes of them.
BUILT = {
    "a function that guards its stack and is handed on": """
        static void on(int n) { char t[20]; sprintf(t, "%d", n); puts(t); }
        int main(void) { signal(SIGUSR1, on); raise(SIGUSR1); return 0; }""",
    "functions of the program's own handed to the library": """
        static int seen; static void on(int n) { seen += n; }
        static int by(const void *a, const void *b) { return *(const int *)a - *(const int *)b; }
        int main(void) {
            int t[5] = {3, 1, 2, 9, 4};
            signal(SIGUSR1, on); raise(SIGUSR1); qsort(t, 5, sizeof *t, by);
            printf("%d %d %d", t[0], t[4], seen == SIGUSR1); return 0; }""",
    "work left for when the program ends": """
        static void bye(void) { puts("bye"); }
        int main(void) { atexit(bye); puts("here"); return 0; }""",
    "a format longer than most": f"""
        int main(void) {{ printf("{"%d " * 240}"{", 1, 2, 3" * 80}); return 0; }}""",
    "a text from its second letter on": """
        int main(void) {
            printf("%six", "fun" + ("a"[0] - 0x60));
            printf("%s", ("hi", "bun") + 1); return 0; }""",
    "the halves of two addresses taken from each other": """
        char set[300] = "zzABCDEFGHIJKLMNOPQRSTUVWXYZ"; int e[4];
        int main(void) {
            for (char *t = "HELLO"; *t; t++) {
                e[1] = strchr(set + 2, *t) - (set + 2);
                e[3] = ((int)(long)strchr(set + 2, *t) - e[1] - (int)(long)(set + 2) + 25) % 26;
                printf("%d %d ", e[1], e[3]); }
            return 0; }""",
}
# What newer releases of gcc refuse outright.
STRICT = ("-Werror=incompatible-pointer-types", "-Werror=int-conversion")


def printed(folder: Path, name: str, *more: str) -> str:
    """What gcc's build of a file prints."""
    flags = ["-fno-strict-overflow", "-fno-strict-aliasing", "-O1", *more]
    made = subprocess.run(
        ["gcc", *flags, "-o", name, f"{name}.c", "-lm"],
        cwd=folder, capture_output=True, text=True, check=False,
    )  # fmt: skip
    errors = [line for line in made.stderr.splitlines() if "error:" in line]
    assert made.returncode == 0, errors
    made = subprocess.run([folder / name], capture_output=True, text=True, check=True, timeout=20)
    return made.stdout


def rewritten(folder: Path, name: str) -> str:
    """What a program prints once it is written anew from a file."""
    assert main(["decompile", str(folder / name), "--abstract", "-o", str(folder / "now.c")]) == 0
    assert "not decompiled" not in (folder / "now.c").read_text()
    return printed(folder, "now", *STRICT)


@needs_clang
@needs_gcc
@pytest.mark.parametrize("what", PROGRAMS)
def test_a_program_written_anew_does_what_it_did(tmp_path: Path, what: str) -> None:
    (tmp_path / "was.c").write_text(HEAD + PROGRAMS[what])
    assert rewritten(tmp_path, "was.c") == printed(tmp_path, "was") != ""


@needs_gcc
@pytest.mark.parametrize("level", ["-O0", "-O2"])
@pytest.mark.parametrize("what", BUILT)
def test_a_built_program_written_anew_does_what_it_did(
    tmp_path: Path, what: str, level: str
) -> None:
    (tmp_path / "was.c").write_text(HEAD + BUILT[what])
    was = printed(tmp_path, "was", level, "-fstack-protector-all")
    assert rewritten(tmp_path, "was") == was != ""
