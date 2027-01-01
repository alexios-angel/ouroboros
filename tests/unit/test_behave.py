"""Whether `tools/behave` tells C that does what a program does from C that does not.

A small program is made here from its own source. Then the tool is given C for its functions,
right in some cases and wrong in others, each wrong in one way only.
"""

from __future__ import annotations

import re
import shutil
import subprocess
import sys
from collections.abc import Callable, Iterator
from pathlib import Path

import pytest
from tests.support import CORPUS, analysed, golden_high

pytest.importorskip("unicorn")
pytestmark = pytest.mark.skipif(
    shutil.which("clang") is None or shutil.which("gcc") is None, reason="needs clang and gcc"
)

from tools.behave import pair  # noqa: E402
from tools.behave.jobs import Job, judged  # noqa: E402
from tools.behave.listing import Listing  # noqa: E402
from tools.behave.program import Program  # noqa: E402
from tools.behave.run import choose  # noqa: E402

# What each function is there for is said by the cases below.
ORIGINAL = """
#include <stdint.h>
#define CALLED __attribute__((noinline, noclone, noipa))

uint32_t count, last;
const char text[] = "a text";
/* Nobody is there. */
void (*hook)(uint32_t) = (void *)0x620000001230;

CALLED uint32_t square(uint32_t a) { return a * a; }
CALLED uint32_t note(uint32_t a) { last = a; return count++; }
CALLED uint32_t many(uint64_t a, uint64_t b, uint64_t c, uint64_t d, uint64_t e, uint64_t f,
                     uint32_t g, uint8_t h) { return last = a + b + c + d + e + f + g + h; }
CALLED uint32_t sum(uint64_t a, uint64_t b, uint64_t c, uint64_t d, uint64_t e,
                    const uint32_t *f, const uint32_t *g) { return last = *f + *g; }
CALLED double half(double a) { count++; return a / 2; }
CALLED void say(const char *what, ...) { last = *what; }
CALLED __attribute__((noreturn)) void stop(uint32_t a) { last = a; for (;;); }
CALLED float third(float a) { count++; return a / 3; }
CALLED void leaves_unset(uint32_t *a) { count++; }
CALLED uint32_t hardly_ever(uint64_t a) { count++; return a % 64 == 63; }
CALLED uint64_t large(uint64_t a) { count++; return a * 0x123456789; }
/* What it looks for is nowhere, so it goes on behind its array, over all that is on the stack. */
CALLED void runs_over(uint32_t a)
{
    volatile uint16_t of[4] = {0};
    for (uint64_t at = 0; of[at] != 0x1234; at++) *(volatile uint32_t *)&last += of[at] * a;
}

uint32_t twice(uint32_t a) { return a * 2; }
uint32_t rare(uint32_t a) { return a == 0x12345 ? 7 : a; }
uint8_t low(uint64_t a) { return a + 1; }
int32_t wider(signed char a) { return a; }
uint32_t calls(uint32_t a) { return note(a + 1); }
uint32_t two_squares(uint32_t a, uint32_t b) { return square(a) - square(b); }
uint32_t two_notes(uint32_t a, uint32_t b) { uint32_t c = note(a); return c + note(b); }
uint32_t written_out(uint32_t a) { return a * a + 1; }
void stores(uint32_t *to, uint32_t a) { to[1] = a; }
uint32_t stores_first(uint32_t a) { count = a; return note(a); }
uint32_t reads(void) { return count ? 1 : 2; }
uint32_t down(uint32_t a) { return a < 2 ? a : down(a / 2) + down(a / 3); }
uint32_t passes_many(uint32_t a) { return many(1, 2, 3, 4, 5, 6, a, 8); }
double real(double a, float b) { return half(a) + b; }
double no_number(double a) { return (a - a) / (a - a); }
void says(uint32_t a) { say(text); say("two", a, 5); }
uint32_t through(uint32_t a) { hook(a); return a; }
uint32_t tells(void (*whom)(uint32_t), uint32_t a) { whom(a); return a; }
uint64_t wide(uint64_t a, uint64_t b, uint64_t c) { return (unsigned __int128)a * b / c; }
uint32_t picks(int32_t a) { uint32_t of[3] = {5, 6, 7}; count = of[1]; return of[a % 3]; }
uint32_t nowhere(uint32_t a) { return a + *(volatile uint32_t *)8; }
uint32_t stops(uint32_t a) { if (a > 5) stop(a); return a; }
void copies(uint64_t *to, const uint64_t *from) { for (int i = 0; i < 9; i++) to[i] = from[i]; }
#define ASKS(name, number) \\
    uint64_t name(uint64_t a, uint64_t b) \\
    { \\
        uint64_t said; \\
        __asm__ volatile("syscall" : "=a"(said) : "a"(number), "D"(a), "S"(b) \\
                         : "rcx", "r11", "memory"); \\
        return said; \\
    }
ASKS(asks, 1)
ASKS(asks_sched_getparam, 143)
ASKS(asks_modify_ldt, 154)
uint64_t unlocks(uint32_t *a)
{
    uint64_t said;
    __asm__ volatile("syscall" : "=a"(said) : "a"(202), "D"(a), "S"(0x87)
                     : "rcx", "r11", "memory");
    return said;
}
uint64_t wakes(uint32_t *a, uint32_t b)
{
    register uint64_t none __asm__("r10") = 0;
    uint64_t said;
    __asm__ volatile("syscall" : "=a"(said) : "a"(202), "D"(a), "S"(b ^ 0x81), "d"(1), "r"(none)
                     : "rcx", "r11", "memory");
    return said;
}
uint64_t guard(void) { uint64_t a; __asm__("mov %%fs:40, %0" : "=r"(a)); return a; }
__attribute__((naked)) void leaves_all(void) { __asm__("ret"); }
CALLED unsigned __int128 both(uint64_t a) { count++; return (unsigned __int128)a << 60; }
uint64_t takes_half(uint64_t a) { return both(a) >> 64; }
float thirds(float a) { return third(a + 1); }
uint32_t gets(void) { uint32_t a; leaves_unset(&a); return a; }
uint32_t ignored(uint32_t a) { leaves_unset(&last); return a; }
uint32_t squares(uint32_t a) { return square(a + 1); }
uint32_t leads_over(uint32_t a) { runs_over(a | 1); return a; }
CALLED uint32_t adds(const uint32_t *a) { return last = a[0] + a[1] + a[2] + a[3]; }
uint32_t shows(uint32_t a) { uint32_t of[4] = {a, a, a, a}; return adds(of); }
uint32_t shows_three(uint32_t a) { uint32_t of[4]; of[0] = of[1] = of[2] = a; return adds(of); }
uint32_t shows_far(uint32_t a)
{
    uint32_t of[100];
    of[90] = of[91] = of[92] = of[93] = a;
    return adds(&of[90]);
}
CALLED uint32_t second_of(const uint64_t *a) { return last = a[1]; }
uint32_t shows_two(uint32_t a) { uint64_t of[2] = {a, a}; return second_of(of); }
CALLED uint32_t is_at(const uint64_t *a, uint64_t b) { return last = *a == b; }
CALLED uint32_t follows(uint32_t **a) { return last = **a; }
uint32_t leads(uint32_t a) { uint32_t of = a, *to = &of; return note(follows(&to)); }
CALLED uint32_t both_of(const uint64_t *a, uint32_t **b) { return last = *a + **b; }
uint32_t leads_near(uint32_t a)
{
    uint64_t of[3] = {1, (uint64_t)&of[2], a};
    return both_of(of, (uint32_t **)&of[1]);
}
CALLED uint32_t first_of_two(const uint32_t *a, const uint32_t *b) { return last = *a; }
uint32_t passes_twice(uint32_t a) { return first_of_two(&a, &a); }
CALLED uint32_t at_last(const uint32_t *a, uint32_t b) { return last = b == 29 ? *a : 0; }
uint32_t repeats(uint32_t a) { for (uint32_t at = 0; at < 30; at++) at_last(&a, at); return 0; }
CALLED uint64_t length_of(const char *a) { uint64_t at = 0; while (a[at]) at++; return at; }
uint64_t unfilled(uint32_t a)
{
    uint32_t next[4] = {a, a, a, 0}, of[4];
    leaves_unset(of);
    leaves_unset(next);
    return length_of((char *)of);
}
CALLED uint32_t first_of(const uint32_t *a) { while (!*a) a++; return last = *a; }
uint32_t all_unset(uint32_t a)
{
    uint32_t next[4] = {a, a, a, 0}, of[4];
    leaves_unset(of);
    leaves_unset(next);
    return first_of(of);
}
CALLED void seeks(const volatile uint32_t *a) { while (*a != 0x1234) last += *a++; }
void unmarked(uint32_t a)
{
    uint32_t next[4] = {a, a, a, 0}, of[4];
    leaves_unset(of);
    leaves_unset(next);
    seeks(of);
}
/* Goes on while all bytes of a number are the same, as they are where nobody has written. */
CALLED uint32_t uneven(const uint32_t *a)
{
    while (*a == (*a >> 8 | *a << 24)) a++;
    return last = *a;
}
uint32_t keeps_guard(void)
{
    uint64_t guard;
    __asm__("mov %%fs:0x28, %0" : "=r"(guard));
    volatile uint64_t kept = guard;
    uint32_t of[4];
    leaves_unset(of);
    return uneven(of);
}
void *chooses(void) { return length_of; }
uint64_t length(const char *a) __attribute__((ifunc("chooses")));
uint64_t measures(const char *a) { return length(a + 1); }
void strides(uint8_t *to) { for (int i = 0; i < 600; i++) to[4096 * i] = 1; }
uint32_t highest(void) { return *(volatile uint32_t *)-8; }
__attribute__((aligned(16))) uint8_t kept[16];
void keeps_text(void) { *(const char **)(kept + 5) = "a text to keep"; }
void *memcpy(void *to, const void *from, uint64_t size);
void keeps_part(uint64_t size) { memcpy(kept, "a text to keep", size % 15); }
uint32_t where(void) { volatile uint32_t a = 1; return (uint32_t)(uintptr_t)&a ^ 0x1234; }
uint32_t aligned(void)
{
    volatile char of[16];
    uintptr_t at = (uintptr_t)of;
    __asm__("" : "+r"(at));
    return at & 15;
}
CALLED void *memcpy(void *to, const void *from, uint64_t size) { count++; return to; }
void *checked(void *to, const void *from, uint64_t size, uint64_t room) __asm__("__memcpy_chk");
CALLED void *checked(void *to, const void *from, uint64_t size, uint64_t room) { return 0; }
uint64_t packs_for(const char *from, uint32_t size, uint64_t (*told)(uint64_t))
{
    char of[64];
    checked(of, from, size, 64);
    return told(size);
}
uint64_t packs(const char *from, uint32_t size)
{
    char of[64];
    return (char *)checked(of, from, size, 64) + size - of;
}
/* From some starts these two copy more than there is room for in a frame, one into its own and
   one out of it, and go on behind the address to return to. */
uint64_t fills(const uint64_t *from, uint32_t size)
{
    uint64_t of[4];
    memcpy(of, from, size);
    return of[0];
}
uint8_t spilled[8];
CALLED void spills(uint32_t a) { uint64_t of[4] = {a}; memcpy(spilled, of, square(a)); }
uint32_t leads_to_spills(uint32_t a) { spills(a + 1); return a; }
/* What these do hangs on where the stack is. */
void tells_where(void) { volatile uint32_t a = 1; hook((uint32_t)(uintptr_t)&a ^ 0x1234); }
void writes_far(void) { volatile char of[16]; of[0x8fffffffe] = 0; }
/* The tool has the new code there. */
uint32_t strays(void) { return *(volatile uint32_t *)0x600000000000; }
/* Each copy is a call only if its size can be anything. */
void scatters(uint8_t *to, uint32_t size)
{
    for (int i = 0; i < 600; i++) memcpy(to + 4096 * i, text, size | 1);
}
uint32_t ends_before(uint64_t a, uint64_t b) { return a + (b | 0xffffffff00000000) < a; }
uint64_t picked(const uint64_t *from, uint64_t a)
{
    uint64_t of[8];
    memcpy(of, from, 8 + a % 8 * 8);
    return of[0];
}
/* The first has a real number from somebody who is passed none. The second keeps one in its
   register behind a call, as a compiler may do it that knows who is called. */
CALLED double scaled(uint32_t a) { count++; return a * 3.25; }
CALLED void rounds(uint32_t a) { last = scaled(a) * 3; }
uint32_t leads_to_rounds(uint32_t a) { rounds(a + 1); return a; }
double stored;
void stores_behind(double);
__asm__(
    ".globl stores_behind\\n .type stores_behind, @function\\n"
    "stores_behind: sub $8, %rsp\\n call leaves_all\\n movsd %xmm0, stored(%rip)\\n"
    "add $8, %rsp\\n ret\\n .size stores_behind, . - stores_behind\\n"
);
uint32_t leads_behind(uint32_t a, double b) { stores_behind(b + 1); return a; }
double root(double a) { __asm__("sqrtsd %1, %0" : "=x"(a) : "x"(a)); return a; }
_Bool overflows(uint32_t a, uint32_t b) { return a + b < a; }
static CALLED uint32_t hidden(uint32_t a) { count += 2; return a; }
uint32_t hides(uint32_t a) { return hidden(a); }
/* There may be none, as `malloc` says it. */
CALLED char *next(char *a) { return count++ ? a : 0; }
uint32_t goes_through(char *a) { uint32_t b = 0; while ((a = next(a))) b++; return b; }
#define TAKES a = next(a); *a = 1;
#define TAKES_MORE TAKES TAKES TAKES TAKES TAKES
uint32_t never_asks(char *a) { TAKES_MORE TAKES_MORE TAKES_MORE TAKES_MORE return 1; }
/* Two functions that end in the same code, one that runs on into the next, and one that has
   its result before it goes on to another, which leaves that alone. Then two that use all
   64 bits of a result, which has only 32 in the first. The last goes on at an address that it
   works out. The project does not know what is there, so that only its size says that this is
   its own. It has a second name, which has no size. */
uint32_t front(uint32_t), back(uint32_t), runs_on(uint32_t), behind(uint32_t), keeps(uint32_t);
uint32_t leaps(uint32_t);
uint64_t doubles(uint64_t), doubles_large(uint64_t);
/* These pass a seventh argument on the stack, and right behind it have a number of their own
   that they give the address of: one in a register, one in that argument. The last passes
   nothing there. It has its number in that place, and what it passes leads to that. */
CALLED uint32_t looks(const uint32_t *const *at) { return last = **at; }
uint32_t in_a_register(uint32_t), in_an_argument(uint32_t), in_an_object(uint32_t);
__asm__(
    ".globl in_a_register, in_an_argument, in_an_object\\n"
    ".type in_a_register, @function\\n .type in_an_argument, @function\\n"
    ".type in_an_object, @function\\n"
    "in_an_object: sub $40, %rsp\\n mov %edi, (%rsp)\\n mov %rsp, 16(%rsp)\\n"
    "lea 16(%rsp), %rdi\\n call looks\\n add $40, %rsp\\n ret\\n"
    ".size in_an_object, . - in_an_object\\n"
    "in_a_register: sub $40, %rsp\\n mov %edi, 12(%rsp)\\n lea 12(%rsp), %r9\\n"
    "movq $last, (%rsp)\\n call sum\\n add $40, %rsp\\n ret\\n"
    ".size in_a_register, . - in_a_register\\n"
    "in_an_argument: sub $40, %rsp\\n mov %edi, 8(%rsp)\\n lea 8(%rsp), %rax\\n"
    "mov $last, %r9d\\n mov %rax, (%rsp)\\n call sum\\n add $40, %rsp\\n ret\\n"
    ".size in_an_argument, . - in_an_argument\\n"
    ".globl doubles, doubles_large\\n"
    ".type doubles, @function\\n .type doubles_large, @function\\n"
    "doubles: call hardly_ever\\n add %rax, %rax\\n ret\\n .size doubles, . - doubles\\n"
    "doubles_large: call large\\n add %rax, %rax\\n ret\\n"
    ".size doubles_large, . - doubles_large\\n"
    ".globl front, back, runs_on, behind, keeps\\n"
    ".type front, @function\\n .type back, @function\\n .type keeps, @function\\n"
    ".type runs_on, @function\\n .type behind, @function\\n"
    "keeps: lea 3(%rdi), %eax\\n jmp leaves_all\\n .size keeps, . - keeps\\n"
    "front: add $1, %edi\\n jmp shared\\n .size front, . - front\\n"
    "back: add $2, %edi\\n shared: lea (%rdi, %rdi), %eax\\n ret\\n .size back, . - back\\n"
    "runs_on: add $1, %edi\\n .size runs_on, . - runs_on\\n"
    "behind: lea 7(%rdi), %eax\\n ret\\n .size behind, . - behind\\n"
    ".globl leaps, also_leaps\\n .type leaps, @function\\n .type also_leaps, @function\\n"
    "also_leaps: leaps: mov %edi, %eax\\n and $1, %eax\\n je 2f\\n 2: shl $4, %eax\\n"
    " lea 1f(%rip), %rcx\\n add %rcx, %rax\\n jmp *%rax\\n"
    " .p2align 4\\n 1: lea 3(%rdi), %eax\\n ret\\n"
    " .p2align 4\\n lea 5(%rdi), %eax\\n ret\\n .size leaps, . - leaps\\n"
);
/* Pieces that a compiler split off from functions. Such a function has put a guard into its
   frame, above the piece, and where to go back to is there as well. One of them has no more use
   for the guard once it has looked at it, and passes on what it puts there. The last ones are
   none: one writes over the guard, one looks for it where no frame is, one goes back to where it
   says itself, one to what nobody has said, and one comes to its end without a guard. */
CALLED __attribute__((noreturn)) void __stack_chk_fail(void) { for (;;); }
/* As a compiler does it that guards the stack. */
#define GUARD(a) __asm__("mov %%fs:40, %0" : "=r"(a))
uint32_t guards(const char *a)
{
    struct { volatile char of[8]; volatile uint64_t guard; } b;
    uint64_t guard;
    GUARD(guard);
    b.guard = guard;
    b.of[length_of(a)] = 1;
    GUARD(guard);
    if (b.guard != guard) __stack_chk_fail();
    return 1;
}
void stops_guarded(void)
{
    struct { uint32_t of[2]; volatile uint64_t guard; } b;
    uint64_t guard;
    GUARD(guard);
    b.guard = guard;
    leaves_unset(b.of);
    stop(b.of[0]);
}
#define STOPS " mov %r15, %rdi\\n call stop\\n"
#define PIECE(name, first, place, last) \\
    ".globl " name "\\n .type " name ", @function\\n " name ": " first \\
    " mov %rbx, %rdi\\n call note\\n mov %r12, %rdi\\n call note\\n mov %r13, %rdi\\n" \\
    " call note\\n mov %r14, %rdi\\n call note\\n mov " place ", %rax\\n" \\
    " sub %fs:40, %rax\\n jne 1f\\n" last \\
    " 1: call __stack_chk_fail\\n .size " name ", . - " name "\\n"
__asm__(
    PIECE("cleans_up", "", "-24(%rbp)", STOPS)
    PIECE("cleans_up_above", "", "40(%rsp)", STOPS)
    PIECE("goes_back", "", "-24(%rbp)", " mov %r15, %rax\\n leave\\n ret\\n")
    PIECE("goes_back_above", "", "24(%rsp)",
          " mov %r15, %rax\\n add $40, %rsp\\n pop %rbx\\n ret\\n")
    PIECE("passes_on", "", "40(%rsp)",
          " mov %r15, 40(%rsp)\\n lea 40(%rsp), %rdi\\n mov %r15, %rsi\\n call is_at\\n" STOPS)
    PIECE("writes_over", " mov %rdi, 40(%rsp)\\n", "40(%rsp)", STOPS)
    PIECE("looks_elsewhere", "", "(%r14)", STOPS)
    PIECE("goes_elsewhere", "", "24(%rsp)",
          " mov %r15, 40(%rsp)\\n add $40, %rsp\\n ret\\n")
    PIECE("goes_anywhere", "", "24(%rsp)", " sub $64, %rsp\\n ret\\n")
    ".globl tells_apart\\n .type tells_apart, @function\\n"
    "tells_apart: push %rbx\\n mov -24(%rbp), %rbx\\n cmp %fs:40, %rbx\\n je 1f\\n"
    " mov $1, %edi\\n call note\\n 1: pop %rbx\\n ret\\n .size tells_apart, . - tells_apart\\n"
);
void _start(void)
{
    front(1); back(1); runs_on(1); behind(1); keeps(1); doubles(1); doubles_large(1); leaps(1);
    in_a_register(1); in_an_argument(1); in_an_object(1);
}
"""

# Another file of it, with a function that is called as one in the first file.
SECOND = """
#include <stdint.h>
extern uint32_t count;
static __attribute__((noinline, noclone, noipa)) uint32_t hidden(uint32_t a)
{
    count += 3;
    return a;
}
uint32_t hides_more(uint32_t a) { return hidden(a); }
"""

# What stands before the functions in each case, and which of these change nothing.
BEFORE = """
#include <stdbool.h>
#include <stdint.h>

uint32_t count;
uint32_t last;
uint64_t hook;
uint32_t square(uint32_t a);
uint32_t note(uint32_t a);
uint32_t many(uint64_t a, uint64_t b, uint64_t c, uint64_t d, uint64_t e, uint64_t f,
              uint32_t g, uint8_t h);
double half(double a);
uint64_t length_of(const char *a);
void say(const char *what, ...);
void stop(uint32_t a);
void leaves_unset(uint32_t *a);
typedef void by_number(uint32_t);
struct both { uint64_t a, b, c; };
static inline uint32_t helped(uint32_t a)
{
    return a + 1;
}

"""


@pytest.fixture(scope="module")
def scratch(tmp_path_factory: pytest.TempPathFactory) -> Path:
    return tmp_path_factory.mktemp("behave")


@pytest.fixture(scope="module")
def program(scratch: Path) -> Iterator[Program]:
    source, second, built = scratch / "small.c", scratch / "second.c", scratch / "small"
    source.write_text(ORIGINAL, encoding="utf-8")
    second.write_text(SECOND, encoding="utf-8")
    options = ["-O1", "-w", "-fno-strict-overflow", "-nostdlib", "-static", "-fno-stack-protector"]
    subprocess.run(["gcc", *options, "-o", built, source, second, "-lgcc"], check=True)
    with analysed(scratch, built) as analysis:
        square, leaps = map(analysis.program.function_named, ("square", "leaps"))
        assert square is not None and leaps is not None
        analysis.program.set_function(square.entry, signature='{"changes": false}')
        # The two blocks up to its jump begin before that, and the others behind it.
        behind = "DELETE FROM blocks WHERE function = ? AND start > ?"
        analysis.program.execute(behind, (leaps.entry, leaps.entry + 16))
        analysis.program.commit()
    small = Program(scratch / "small.ouro")
    choose(small)
    yield small


Told = Callable[[str], pair.Verdict]


@pytest.fixture
def told(program: Program) -> Told:
    """What the tool says of one function, given as C."""

    def tell(text: str) -> pair.Verdict:
        listing = Listing.read(f"{BEFORE}{text}\n")
        (name,) = listing.functions
        return pair.verdict_on(program, listing, name)

    return tell


RIGHT = {
    "a number": "uint32_t twice(uint32_t a)\n{\n    return a + a;\n}",
    "a branch that is hardly ever taken": (
        "uint32_t rare(uint32_t a)\n{\n    if (a == 0x12345) return 7;\n    return a;\n}"
    ),
    "a number of which only a part counts": "uint8_t low(uint8_t a)\n{\n    return a + 1;\n}",
    "a small number with a sign": "uint32_t wider(int8_t a)\n{\n    return (int32_t)a;\n}",
    "a call": "uint32_t calls(uint32_t a)\n{\n    return note(helped(a));\n}",
    "calls that change nothing, in another order": (
        "uint32_t two_squares(uint32_t a, uint32_t b)\n"
        "{\n    uint32_t c = square(b);\n    return square(a) - c;\n}"
    ),
    "a call of what the original has written out": (
        "uint32_t written_out(uint32_t a)\n{\n    return square(a) + 1;\n}"
    ),
    "memory": "void stores(uint32_t *to, uint32_t a)\n{\n    *(to + 1) = a;\n}",
    "memory before a call": (
        "uint32_t stores_first(uint32_t a)\n{\n    count = a;\n    return note(a);\n}"
    ),
    "memory that is zero at the start": (
        "uint32_t reads(void)\n{\n    return count == 0 ? 2 : 1;\n}"
    ),
    "a function that calls itself": (
        "uint32_t down(uint32_t a)\n"
        "{\n    if (a < 2) return a;\n    uint32_t b = down(a / 2);\n    return b + down(a / 3);\n}"
    ),
    "arguments on the stack": (
        "uint32_t passes_many(uint32_t a)\n{\n    return many(1, 2, 3, 4, 5, 6, a, 8);\n}"
    ),
    "real numbers": "double real(double a, float b)\n{\n    return (double)b + half(a);\n}",
    "what is no number": "double no_number(double a)\n{\n    return -((a - a) / (a - a));\n}",
    "texts, and a call that passes more than another": (
        'void says(uint32_t a)\n{\n    say("a text");\n    say("two", a, 5);\n}'
    ),
    "a call of an address": (
        "uint32_t through(uint32_t a)\n{\n    ((by_number *)hook)(a);\n    return a;\n}"
    ),
    "an argument that is unknown and that nobody looks at": (
        "uint32_t ignored(uint32_t a)\n{\n    leaves_unset(0 /* undefined */);\n    return a;\n}"
    ),
    "numbers of 128 bits": (
        "uint64_t wide(uint64_t a, uint64_t b, uint64_t c)\n"
        "{\n    return (unsigned __int128)b * a / c;\n}"
    ),
    "an array that a strange number leads out of": (
        "uint32_t picks(int32_t a)\n"
        "{\n    uint32_t of[3];\n    of[0] = 5;\n    of[1] = 6;\n    of[2] = 7;\n"
        "    count = 6;\n    return of[a % 3];\n}"
    ),
    "the same in a structure": (
        "uint32_t picks(int32_t a)\n"
        "{\n    struct both of;\n    of.a = 0x600000005;\n    *(uint32_t *)&of.b = 7;\n"
        "    count = 6;\n    return ((uint32_t *)&of)[a % 3];\n}"
    ),
    "a call that never comes back": (
        "uint32_t stops(uint32_t a)\n{\n    if (a >= 6) stop(a);\n    return a;\n}"
    ),
    "a stack where the caller has put it": "uint32_t aligned(void)\n{\n    return 0;\n}",
    "a byte that is written far from the stack": (
        "void writes_far(void)\n"
        "{\n    uint8_t of[64];\n    *(uint8_t *)((uint64_t)of + 0x8fffffffe) = 0;\n}"
    ),
    "a byte that is written over the guard from some starts": (
        "uint32_t guards(char *a)\n"
        "{\n    uint8_t of[8];\n    *(uint8_t *)((uint64_t)of + length_of(a)) = 1;\n"
        "    return 1;\n}"
    ),
    "a pointer that goes over the end of memory": (
        "uint32_t ends_before(uint8_t *a, uint64_t b)\n"
        "{\n    return a + (b | 0xffffffff00000000) < a;\n}"
    ),
    "a pointer to a structure that is set later": (
        "void stores(uint32_t *to, uint32_t a)\n"
        "{\n    struct both *b;\n    b = (struct both *)to;\n    *((uint32_t *)&b->a + 1) = a;\n}"
    ),
    "a copy": (
        "void copies(uint64_t *to, uint64_t *from)\n"
        "{\n    for (int i = 0; i != 9; i++) {\n        to[i] = from[i];\n    }\n}"
    ),
}

# The C, and what has to stand in the reason.
WRONG = {
    "an argument that is unknown": (
        "uint32_t calls(uint32_t a)\n{\n    return note(0 /* undefined */);\n}",
        "call 1: the original has note(1), and the C note(?)",
    ),
    "a number": ("uint32_t twice(uint32_t a)\n{\n    return a * 3;\n}", "gives back"),
    "a branch that is hardly ever taken": (
        "uint32_t rare(uint32_t a)\n{\n    if (a == 0x12345) return 8;\n    return a;\n}",
        "a = 0x12345: gives back 7, and the C 8",
    ),
    "how wide the result is": (
        "uint64_t low(uint64_t a)\n{\n    return a + 1;\n}", "gives back",
    ),
    "the sign of an argument": ("uint32_t wider(uint8_t a)\n{\n    return a;\n}", "gives back"),
    "what is passed": (
        "uint32_t calls(uint32_t a)\n{\n    return note(a);\n}",
        "a = 0: call 1: the original has note(1), and the C note(0)",
    ),
    "who is called": ("uint32_t calls(uint32_t a)\n{\n    return square(a + 1);\n}", "note("),
    "a call that is missing": (
        "uint32_t calls(uint32_t a)\n{\n    return 0;\n}",
        "only the original goes on to call note(...)",
    ),
    "a call too many": (
        "uint32_t twice(uint32_t a)\n{\n    ((by_number *)hook)(a);\n    return a * 2;\n}",
        "only the C goes on to call",
    ),
    "a call too many of a function of the program": (
        "uint32_t twice(uint32_t a)\n{\n    note(a);\n    return a * 2;\n}", "at the end",
    ),
    "calls that change something, in another order": (
        "uint32_t two_notes(uint32_t a, uint32_t b)\n"
        "{\n    uint32_t c = note(b);\n    return c + note(a);\n}",
        "call 1: the original has note(",
    ),
    "what is passed to what the original has written out": (
        "uint32_t written_out(uint32_t a)\n{\n    return square(a + 1) + 1;\n}", "gives back",
    ),
    "where something is stored": (
        "void stores(uint32_t *to, uint32_t a)\n{\n    to[2] = a;\n}", "at the end 0x62",
    ),
    "memory that is written after a call": (
        "uint32_t stores_first(uint32_t a)\n"
        "{\n    uint32_t b = note(a);\n    count = a;\n    return b;\n}",
        "holds",
    ),
    "memory that is not zero any more": (
        "uint32_t reads(void)\n{\n    return 2;\n}", "gives back 1, and the C 2",
    ),
    "a call of itself": (
        "uint32_t down(uint32_t a)\n"
        "{\n    if (a < 2) return a;\n"
        "    uint32_t b = down(a / 2);\n    return b + down(a / 4);\n}",
        "down(",
    ),
    "an argument on the stack": (
        "uint32_t passes_many(uint32_t a)\n{\n    return many(1, 2, 3, 4, 5, 6, a, 9);\n}",
        "6, 0, 8), and the C",
    ),
    "a real argument": (
        "double real(double a, float b)\n{\n    return (double)b + half(a + 1);\n}", "half(",
    ),
    "a real result": (
        "double real(double a, float b)\n{\n    return (double)b - half(a);\n}", "gives back",
    ),
    "a text": (
        'void says(uint32_t a)\n{\n    say("a test");\n    say("two", a, 5);\n}',
        'say("a text"), and the C say("a test")',
    ),
    "what one call passes more than another": (
        'void says(uint32_t a)\n{\n    say("a text");\n    say("two", a, 6);\n}', "5), and the C",
    ),
    "what is passed to an address": (
        "uint32_t through(uint32_t a)\n{\n    ((by_number *)hook)(a + 1);\n    return a;\n}",
        "(0), and the C",
    ),
    "a number of 128 bits": (
        "uint64_t wide(uint64_t a, uint64_t b, uint64_t c)\n{\n    return a * b / c;\n}",
        "gives back",
    ),
    "an element of an array": (
        "uint32_t picks(int32_t a)\n"
        "{\n    uint32_t of[3];\n    of[0] = 5;\n    of[1] = 6;\n    of[2] = 8;\n"
        "    count = 6;\n    return of[a % 3];\n}",
        "gives back 7, and the C 8",
    ),
    "a loop without an end": (
        "uint32_t twice(uint32_t a)\n{\n    while (a > 9) count = a;\n    return a * 2;\n}",
        "the original returns, and the C runs for more than",
    ),
    "what comes before a call that never comes back": (
        "uint32_t stops(uint32_t a)\n{\n    if (a >= 6) stop(a + 1);\n    return a;\n}", "stop(",
    ),
    "how much is copied": (
        "void copies(uint64_t *to, uint64_t *from)\n"
        "{\n    for (int i = 0; i != 8; i++) {\n        to[i] = from[i];\n    }\n}",
        "at the end",
    ),
}  # fmt: skip

NOT_TOLD = {
    "C that is none": (
        "uint32_t twice(uint32_t a)\n{\n    return b;\n}",
        "does not compile: use of undeclared identifier 'b'",
    ),
    "a function that never ends well": (
        "uint32_t nowhere(uint32_t a)\n{\n    return a;\n}", "no start is worth anything",
    ),
    "a function that reads at the highest address there is": (
        "uint32_t highest(void)\n{\n    return 0;\n}",
        "mostly the original stops: Invalid memory read",
    ),
    "a function that gives back where its stack is": (
        "uint32_t where(void)\n"
        "{\n    volatile uint32_t a[9];\n    *a = 1;\n"
        "    return (uint32_t)(uintptr_t)a ^ 0x1234;\n}",
        "mostly the original does something else when its stack is elsewhere",
    ),
    "a function that tells nobody knows whom where its stack is": (
        "void tells_where(void)\n{\n    ((by_number *)hook)(0);\n}",
        "mostly the original does something else when its stack is elsewhere",
    ),
    "a function that reads where the tool has the new code": (
        "uint32_t strays(void)\n{\n    return *(uint32_t *)0x600000000000;\n}",
        "mostly the original stops: Invalid memory read",
    ),
    "a function that needs much memory": (
        "void strides(uint8_t *to)\n{\n    to[0] = 1;\n}",
        "mostly the original needs more than 2 MiB of memory",
    ),
    "a function that copies to much memory": (
        "void scatters(uint8_t *to, uint32_t size)\n{\n    to[0] = 1;\n}",
        "mostly the original needs more than 2 MiB of memory",
    ),
    "a function that is not there": (
        "uint32_t other(uint32_t a)\n{\n    return a;\n}",
        "the program has no function of this name",
    ),
    "a structure that is passed": (
        "struct both twice(uint32_t a)\n"
        "{\n    return (struct both){a, a, a};\n}",
        "a value of type `struct both`",
    ),
}  # fmt: skip


def piece(name: str, last: str, takes: str = "void") -> str:
    """The C of a piece that was split off from a function. It says nothing of the guard."""
    held = ["in_RBX", "in_R12", "in_R13", "in_R14"]
    told = "".join(f"    uint64_t {one};\n" for one in [*held, "in_R15"])
    calls = "".join(f"    FUN_{{note}}({one});\n" for one in held)
    return f"uint64_t FUN_{{{name}}}({takes})\n{{\n{told}\n{calls}    {last};\n}}"


def passes_on(second: str) -> str:
    """The C of the piece that puts something where the guard was, and has a function look
    whether it is there."""
    last = f"frame_8 = in_R15;\n    FUN_{{is_at}}(&frame_8, {second});\n    FUN_{{stop}}(in_R15)"
    return piece("passes_on", last).replace("{\n", "{\n    uint64_t frame_8;\n", 1)


# C that says nothing but the functions, as other programs write it. `{name}` stands for the
# address of a function. Of several functions the last one is looked at.
BARE_RIGHT = {
    "a call, with something nobody reads after what is passed": (
        "uint64_t FUN_{calls}(uint32_t param_1)\n"
        "{\n    uint64_t local_1;\n\n    return FUN_{note}(param_1 + 1, local_1, 7);\n}"
    ),
    "a service of the system": (
        "uint64_t FUN_{asks}(uint64_t param_1, uint64_t param_2)\n"
        "{\n    uint64_t in_RDX;\n\n    return syscall(1, param_1, param_2, in_RDX);\n}"
    ),
    "a service by its name": (
        "uint64_t FUN_{asks}(uint64_t param_1, uint64_t param_2)\n"
        "{\n    uint64_t in_RDX;\n\n    return sys_write(param_1, param_2, in_RDX);\n}"
    ),
    "a service that is given more than it takes": (
        "uint64_t FUN_{asks}(uint64_t param_1, uint64_t param_2)\n"
        "{\n    uint64_t in_RDX;\n\n    return syscall(1, param_1, param_2, in_RDX, 5);\n}"
    ),
    "a service that only a header knows": (
        "uint64_t FUN_{asks_sched_getparam}(uint64_t param_1, uint64_t param_2)\n"
        "{\n    return syscall(143, param_1, param_2, 5);\n}"
    ),
    "a service that takes less for what it is to do": (
        "uint64_t FUN_{unlocks}(uint64_t param_1)\n"
        "{\n    uint64_t local_1;\n\n    return syscall(202, param_1, 0x87, local_1);\n}"
    ),
    "a service that is asked for what no caller would": (
        "uint64_t FUN_{wakes}(uint64_t param_1, uint32_t param_2)\n"
        "{\n    return syscall(202, param_1, param_2 ^ 0x81, 1, 0);\n}"
    ),
    "a copy onto the stack": (
        "uint64_t FUN_{picked}(uint64_t param_1, uint64_t param_2)\n"
        "{\n    uint64_t frame_48[8];\n\n"
        "    memcpy(frame_48, param_1, (param_2 & 7) * 8 + 8);\n    return *frame_48;\n}"
    ),
    "what nobody reads on the stack": (
        "uint32_t FUN_{passes_many}(uint32_t param_1)\n"
        "{\n    return FUN_{many}(1, 2, 3, 4, 5, 6, param_1, 8, 9);\n}"
    ),
    "a call of nobody knows whom": (
        "uint32_t FUN_{tells}(code *param_1, uint32_t param_2)\n"
        "{\n    (*param_1)(param_2);\n    return param_2;\n}"
    ),
    "two calls that pass what nobody reads": (
        "uint32_t FUN_{two_notes}(uint32_t param_1, uint32_t param_2)\n"
        "{\n    uint32_t local_1;\n\n    local_1 = FUN_{note}(param_1, 7);\n"
        "    return local_1 + (uint32_t)FUN_{note}(param_2, 7);\n}"
    ),
    "a choice that nobody has made": (
        "uint32_t FUN_{stops}(uint32_t param_1)\n"
        "{\n    uint32_t local_1;\n    uint32_t local_2;\n\n    if (param_1 >= 6) {\n"
        "        if (local_1 == 3) {\n            local_2 = 1;\n        } else {\n"
        "            local_2 = 2;\n        }\n        FUN_{stop}(param_1, local_2);\n    }\n"
        "    return param_1;\n}"
    ),
    "what somebody else was to fill in and did not": (
        "uint32_t FUN_{gets}(void)\n"
        "{\n    uint32_t frame_c;\n\n    FUN_{leaves_unset}(&frame_c);\n    return frame_c;\n}"
    ),
    "a real number of 32 bits that is passed": (
        "float FUN_{third}(float param_1)\n{\n    return param_1 / 3;\n}\n\n"
        "float FUN_{thirds}(float param_1)\n{\n    return FUN_{third}(param_1 + 1);\n}"
    ),
    "a result that a call leaves alone": (
        "uint32_t FUN_{keeps}(uint32_t param_1)\n"
        "{\n    FUN_{leaves_all}();\n    return param_1 + 3;\n}"
    ),
    "a result that nobody takes, of somebody who gives none": (
        "uint32_t FUN_{keeps}(uint32_t param_1)\n"
        "{\n    ((double (*)(void))0x{leaves_all})();\n    return param_1 + 3;\n}"
    ),
    "what a register held at the start": (
        "uint64_t FUN_{leaves_all}(void)\n{\n    uint64_t in_RAX;\n\n    return in_RAX;\n}"
    ),
    "what a thread has of its own": (
        "uint64_t FUN_{guard}(void)\n"
        "{\n    uint64_t in_FS_OFFSET;\n\n    return *(uint64_t *)(in_FS_OFFSET + 40);\n}"
    ),
    "a number of 128 bits that is given back": (
        "uint64_t FUN_{takes_half}(uint64_t param_1)\n"
        "{\n    uint128_t local_1;\n\n    local_1 = FUN_{both}(param_1);\n"
        "    return (uint64_t)(local_1 >> 64);\n}"
    ),
    "code that two functions share": (
        "uint32_t FUN_{front}(uint32_t param_1)\n{\n    return (param_1 + 1) * 2;\n}"
    ),
    "code that runs on into the next function": (
        "uint32_t FUN_{runs_on}(uint32_t param_1)\n{\n    return FUN_{behind}(param_1 + 1);\n}"
    ),
    "code that only the size of a function tells of": (
        "uint32_t FUN_{leaps}(uint32_t param_1)\n{\n    return param_1 + (param_1 & 1 ? 5 : 3);\n}"
    ),
    "an operation, and a lock nobody waits for": (
        "uint32_t FUN_{calls}(uint32_t param_1)\n"
        "{\n    LOCK();\n    param_1 = param_1 + 1 + carry32(param_1, 0);\n    UNLOCK();\n"
        "    return (uint32_t)FUN_{note}(param_1);\n}"
    ),
    "a number where an address belongs": (
        "uint32_t FUN_{reads}(void)\n"
        "{\n    uint32_t *local_1;\n\n    local_1 = 0x{count};\n"
        "    return *local_1 == 0 ? 2 : 1;\n}"
    ),
}
BARE_RIGHT |= {
    "an array on the stack that somebody is told of": (
        "uint32_t FUN_{shows}(uint32_t param_1)\n"
        "{\n    uint32_t frame_28[4];\n\n    frame_28[0] = param_1;\n"
        "    frame_28[1] = param_1;\n    frame_28[2] = param_1;\n    frame_28[3] = param_1;\n"
        "    return FUN_{adds}(frame_28);\n}"
    ),
    "a number right behind an argument, shown by a register": (
        "uint32_t FUN_{in_a_register}(uint32_t param_1)\n"
        "{\n    uint32_t frame_24;\n\n    frame_24 = param_1;\n"
        "    return FUN_{sum}(param_1, 0, 0, 0, 0, &frame_24, 0x{last});\n}"
    ),
    "a number right behind an argument, shown by that": (
        "uint32_t FUN_{in_an_argument}(uint32_t param_1)\n"
        "{\n    uint32_t frame_28;\n\n    frame_28 = param_1;\n"
        "    return FUN_{sum}(param_1, 0, 0, 0, 0, 0x{last}, &frame_28);\n}"
    ),
    "a number where an argument would be, shown by what is passed": (
        "uint32_t FUN_{in_an_object}(uint32_t param_1)\n"
        "{\n    uint32_t frame_28;\n    uint32_t *frame_18;\n\n    frame_28 = param_1;\n"
        "    frame_18 = &frame_28;\n    return FUN_{looks}(&frame_18);\n}"
    ),
    "half of a result that was there before": (
        "uint128_t FUN_{squares}(uint32_t param_1)\n"
        "{\n    return (uint128_t)FUN_{square}(param_1 + 1);\n}"
    ),
    "the upper half of a result that is said to have none": (
        "uint64_t FUN_{both}(uint64_t param_1)\n{\n    return param_1;\n}\n\n"
        "uint64_t FUN_{takes_half}(uint64_t param_1)\n"
        "{\n    return FUN_{both}(param_1) >> 64;\n}"
    ),
    "a result of 32 bits with nothing above them": (
        "uint32_t FUN_{hardly_ever}(uint64_t param_1)\n{\n    return param_1 % 64 == 63;\n}\n\n"
        "uint64_t FUN_{doubles}(uint64_t param_1)\n"
        "{\n    return (uint64_t)FUN_{hardly_ever}(param_1) * 2;\n}"
    ),
    "a truth value": (
        "uint32_t FUN_{rare}(uint32_t param_1)\n"
        "{\n    bool local_1;\n\n    local_1 = param_1 == 0x12345;\n"
        "    return local_1 ? 7 : param_1;\n}"
    ),
    "a truth value that is passed": (
        "uint32_t FUN_{calls}(uint32_t param_1)\n{\n    return FUN_{note}(param_1 + true);\n}"
    ),
    "a name of data": (
        "extern uint32_t count;\n\nuint32_t FUN_{reads}(void)\n{\n    return count == 0 ? 2 : 1;\n}"
    ),
    "the place of a function": (
        "uint128_t FUN_{length_of}(uint8_t *param_1)\n{\n    return *param_1;\n}\n\n"
        "uint64_t FUN_{chooses}(void)\n{\n    return (uint64_t)FUN_{length_of};\n}"
    ),
    "the place of a text at an odd place": (
        "void FUN_{keeps_text}(void)\n"
        '{\n    *(uint64_t *)(0x{kept} + 5) = (uint64_t)"a text to keep";\n}'
    ),
    "a checked copy with a call through a pointer behind it": (
        "uint64_t FUN_{packs_for}(uint64_t *param_1, uint32_t param_2, uint64_t param_3)\n"
        "{\n    uint8_t frame_58[64];\n\n"
        "    __memcpy_chk(frame_58, param_1, (uint64_t)param_2, 64);\n"
        "    return ((uint64_t (*)(uint64_t))param_3)((uint64_t)param_2);\n}"
    ),
    "how long a copy is that was checked": (
        "uint64_t FUN_{packs}(uint64_t *param_1, uint32_t param_2)\n"
        "{\n    uint8_t frame_58[64];\n\n"
        "    return (uint64_t)__memcpy_chk(frame_58, param_1, (uint64_t)param_2, 64)"
        " + param_2 - (uint64_t)frame_58;\n}"
    ),
    "a copy of a text that the C has itself": (
        "void FUN_{keeps_part}(uint64_t param_1)\n"
        '{\n    memcpy(0x{kept}, "a text to keep", param_1 % 15);\n}'
    ),
    "a copy that is too large for the frame from some starts": (
        "uint64_t FUN_{fills}(uint64_t *param_1, uint32_t param_2)\n"
        "{\n    uint64_t frame_48[8];\n\n    memcpy(frame_48, param_1, (uint64_t)param_2);\n"
        "    return *frame_48;\n}"
    ),
    "an argument to somebody who copies more than his frame": (
        "uint32_t FUN_{leads_to_spills}(uint32_t param_1)\n"
        "{\n    FUN_{spills}(param_1 + 1);\n    return param_1;\n}"
    ),
    "an argument to somebody who has a real number from another": (
        "uint32_t FUN_{leads_to_rounds}(uint32_t param_1)\n"
        "{\n    FUN_{rounds}(param_1 + 1);\n    return param_1;\n}"
    ),
    "a guarded function that ends with what somebody left in its frame": (
        "void FUN_{stops_guarded}(void)\n"
        "{\n    uint32_t frame_28[2];\n\n    FUN_{leaves_unset}(frame_28);\n"
        "    FUN_{stop}(*frame_28);\n}"
    ),
    "a piece that goes by the guard of its function": piece("cleans_up", "FUN_{stop}(in_R15)"),
    "a piece that has the guard above it": piece("cleans_up_above", "FUN_{stop}(in_R15)"),
    "a piece with the guard where an argument would be": piece(
        "cleans_up_above",
        "FUN_{stop}(in_R15)",
        ", ".join(f"uint64_t param_{at}" for at in range(1, 13)),
    ),
    "a piece that passes on what it puts where the guard was": passes_on("in_R15"),
    "a piece that goes back for its function": piece("goes_back", "return in_R15"),
    "a piece that has where to go back to above it": piece("goes_back_above", "return in_R15"),
}
BARE_WRONG = {
    "an argument on the stack that is left out, and leads behind itself": (
        "uint32_t FUN_{in_an_argument}(uint32_t param_1)\n"
        "{\n    uint32_t frame_28;\n\n    frame_28 = param_1;\n"
        "    return FUN_{sum}(param_1, 0, 0, 0, 0, 0x{last});\n}",
        "call 1: the original has sum(",
    ),
    "an argument that is read": (
        "uint64_t FUN_{calls}(uint32_t param_1)\n{\n    return FUN_{note}(param_1 + 2, 7);\n}",
        ", and the C note(2, 7)",
    ),
    "an argument on the stack": (
        "uint32_t FUN_{passes_many}(uint32_t param_1)\n"
        "{\n    return FUN_{many}(1, 2, 3, 4, 5, 6, param_1, 9);\n}",
        ", and the C many(1, 2, 3, 4, 5, 6, 0, 9)",
    ),
    "a call that passes nothing": (
        "uint64_t FUN_{calls}(uint32_t param_1)\n{\n    return FUN_{note}();\n}",
        "call 1: the original has note(1), and the C note()",
    ),
    "an argument on the stack that is left out": (
        "uint32_t FUN_{passes_many}(uint32_t param_1)\n"
        "{\n    return FUN_{many}(1, 2, 3, 4, 5, 6);\n}",
        "call 1: the original has many(1, 2, 3, 4, 5, 6, 0), and the C many(1, 2, 3, 4, 5, 6)",
    ),
    "what is passed to somebody who comes to no end": (
        "uint32_t FUN_{leads_over}(uint32_t param_1)\n"
        "{\n    FUN_{runs_over}(param_1 | 3);\n    return param_1;\n}",
        "call 1: the original has runs_over(1), and the C runs_over(3)",
    ),
    "how long a checked copy is, from a wrong place": (
        "uint64_t FUN_{packs}(uint64_t *param_1, uint32_t param_2)\n"
        "{\n    uint8_t frame_58[64];\n\n"
        "    return (uint64_t)__memcpy_chk(frame_58, param_1, (uint64_t)param_2, 64)"
        " + param_2 - (uint64_t)frame_58 - 4;\n}",
        "gives back 0, and the C 0xfffffffffffffffc",
    ),
    "a copy that is checked for less room": (
        "uint64_t FUN_{packs}(uint64_t *param_1, uint32_t param_2)\n"
        "{\n    uint8_t frame_58[64];\n\n"
        "    return (uint64_t)__memcpy_chk(frame_58, param_1, (uint64_t)param_2, 0)"
        " + param_2 - (uint64_t)frame_58;\n}",
        "only the C goes on to call __chk_fail(",
    ),
    "what is passed to somebody who copies more than his frame": (
        "uint32_t FUN_{leads_to_spills}(uint32_t param_1)\n"
        "{\n    FUN_{spills}(param_1 + 2);\n    return param_1;\n}",
        "call 1: the original has spills(1), and the C spills(2)",
    ),
    "a real number that goes by a call, left out": (
        "uint32_t FUN_{leads_behind}(uint32_t param_1, double param_2)\n"
        "{\n    FUN_{stores_behind}();\n    return param_1;\n}",
        "), and the C stores_behind()",
    ),
    "a real number that is left out": (
        "float FUN_{third}(float param_1)\n{\n    return param_1 / 3;\n}\n\n"
        "float FUN_{thirds}(float param_1)\n{\n    return FUN_{third}();\n}",
        "), and the C third()",
    ),
    "a copy that is given nothing": (
        "uint64_t FUN_{picked}(uint64_t param_1, uint64_t param_2)\n"
        "{\n    uint64_t frame_48[8];\n\n    memcpy();\n    return *frame_48;\n}",
        "the original returns, and the C ",
    ),
    "one call twice": (
        "uint32_t FUN_{two_notes}(uint32_t param_1, uint32_t param_2)\n"
        "{\n    uint32_t local_1;\n\n    local_1 = FUN_{note}(param_1, 7);\n"
        "    return local_1 + (uint32_t)FUN_{note}(param_1, 7);\n}",
        "call 2: the original has note(",
    ),
    "calls in another order": (
        "uint32_t FUN_{two_notes}(uint32_t param_1, uint32_t param_2)\n"
        "{\n    uint32_t local_1;\n\n    local_1 = FUN_{note}(param_2, 7);\n"
        "    return local_1 + (uint32_t)FUN_{note}(param_1, 7);\n}",
        "call 1: the original has note(",
    ),
    "a result that a call leaves alone": (
        "uint32_t FUN_{keeps}(uint32_t param_1)\n"
        "{\n    FUN_{leaves_all}();\n    return param_1 + 4;\n}",
        "param_1 = 0: gives back 3, and the C 4",
    ),
    "a register that the system reads": (
        "uint64_t FUN_{asks}(uint64_t param_1, uint64_t param_2)\n"
        "{\n    return syscall(1, param_1, param_2, 5);\n}",
        "the original has syscall(1, 0, 0, ",
    ),
    "what the system gives back is lost": (
        "uint64_t FUN_{asks}(uint64_t param_1, uint64_t param_2)\n"
        "{\n    uint64_t in_RDX;\n\n    syscall(1, param_1, param_2, in_RDX);\n    return 1;\n}",
        ", and the C 1",
    ),
    "what the system is given": (
        "uint64_t FUN_{asks}(uint64_t param_1, uint64_t param_2)\n"
        "{\n    return syscall(1, param_2, param_1);\n}",
        "the original has syscall(1, 0, ",
    ),
    "the end of code that runs on": (
        "uint64_t FUN_{runs_on}(uint32_t param_1)\n"
        "{\n    uint64_t in_RAX;\n\n    return in_RAX;\n}",
        "only the original goes on to call behind(...)",
    ),
    "code that only the size of a function tells of": (
        "uint32_t FUN_{leaps}(uint32_t param_1)\n"
        "{\n    return param_1 + (param_1 & 1 ? 4 : 3);\n}",
        "gives back",
    ),
    "a result of 64 bits that is said to have 32": (
        "uint32_t FUN_{large}(uint64_t param_1)\n{\n    return param_1;\n}\n\n"
        "uint64_t FUN_{doubles_large}(uint64_t param_1)\n"
        "{\n    return (uint64_t)FUN_{large}(param_1) * 2;\n}",
        "param_1 = 0: gives back 0x",
    ),
    "the place of another text at an odd place": (
        "void FUN_{keeps_text}(void)\n"
        "{\n    *(uint64_t *)(0x{kept} + 5) = (uint64_t)\"a text to keen\";\n}",
        " holds ",
    ),
    "what is behind a text's place at an odd place": (
        "void FUN_{keeps_text}(void)\n"
        "{\n    *(uint64_t *)(0x{kept} + 5) = (uint64_t)\"a text to keep\";\n"
        "    *(uint8_t *)(0x{kept} + 14) = 0x99;\n}",
        " holds ",
    ),
    "what a piece does after it looked at the guard": (
        piece("cleans_up", "FUN_{stop}(in_RBX)"), "call 5: the original has stop(",
    ),
    "what a piece does that has the guard above it": (
        piece("cleans_up_above", "FUN_{stop}(in_RBX)"), "call 5: the original has stop(",
    ),
    "what matters only for what a piece puts where the guard was": (
        passes_on("in_RBX"), "call 5: the original has is_at(",
    ),
    "what a piece gives back for its function": (
        piece("goes_back", "return in_RBX"), "gives back",
    ),
    "what code does only where there is no guard, if it comes to its end without one": (
        "void FUN_{tells_apart}(void)\n{\n}", "only the original goes on to call note(",
    ),
    "a guard that the code itself has written over": (
        piece("writes_over", "FUN_{stop}(in_R15)"), "goes on to call __stack_chk_fail(",
    ),
    "a guard that is in no frame": (
        piece("looks_elsewhere", "FUN_{stop}(in_R15)"), "goes on to call __stack_chk_fail(",
    ),
    "code that goes back to where it says itself": (
        piece("goes_elsewhere", "return in_R15"), "goes on to call what is at 0x",
    ),
}  # fmt: skip
BARE_NOT_TOLD = {
    "an operation that nobody has written out": (
        "uint32_t FUN_{twice}(uint32_t param_1)\n{\n    return vpaddd_avx2(param_1, param_1);\n}",
        "uses `vpaddd_avx2`, and nobody says what that does",
    ),
    "the library's function for a service": (
        "uint64_t FUN_{asks}(uint64_t param_1, uint64_t param_2)\n"
        "{\n    uint64_t in_RDX;\n\n    return write(param_1, param_2, in_RDX);\n}",
        "uses `write`, and nobody says what that does",
    ),
    "a register the emulator does not have": (
        "uint64_t FUN_{leaves_all}(void)\n{\n    uint64_t in_SSP;\n\n    return in_SSP;\n}",
        "asks for the register `SSP`",
    ),
    "a service that nobody says the arguments of": (
        "uint64_t FUN_{asks_modify_ldt}(uint64_t param_1, uint64_t param_2)\n"
        "{\n    return syscall(154, param_1, param_2, 5);\n}",
        "calls syscall, the C passes something else, and nobody can say if that matters",
    ),
    "something else that is passed to nobody knows whom": (
        "uint32_t FUN_{tells}(code *param_1, uint32_t param_2)\n"
        "{\n    (*param_1)(param_2, 7);\n    return param_2;\n}",
        "calls an address, the C passes something else, and nobody can say if that matters",
    ),
    "what is passed to somebody who comes to no end": (
        "uint32_t FUN_{leads_over}(uint32_t param_1)\n"
        "{\n    FUN_{runs_over}(param_1 | 1);\n    return param_1;\n}",
        "calls runs_over, the C passes something else, and nobody can say if that matters",
    ),
    "code that goes back to what nobody has said": (
        piece("goes_anywhere", "return in_R15"),
        "reads from the stack what nobody has written",
    ),
}
# The C, and whether there is a way on which it reads a variable that nobody has set.
UNSET = {
    "never set": ("    return local_1 + param_1;\n", True),
    "set on one of two ways": (
        "    if (param_1 > 7) {\n        local_1 = 1;\n    }\n    return local_1;\n", True,
    ),
    "set on each way": (
        "    if (param_1 > 7) {\n        local_1 = 1;\n    } else {\n        local_1 = 2;\n    }\n"
        "    return local_1;\n",
        False,
    ),
    "set but never read": ("    local_1 = 1;\n    return param_1;\n", False),
    "filled in by somebody else": (
        "    FUN_{leaves_unset}(&local_1);\n    return local_1;\n", False,
    ),
    "a register": ("    return in_RAX + param_1;\n", False),
}  # fmt: skip


def shows(name: str, last: str, size: int = 4, first: int = 0) -> str:
    """The C of a function that passes on an array from its first number on. `last` is what it
    puts into it in the end."""
    told = "".join(f"    frame_28[{first + at}] = param_1;\n" for at in range(3))
    return (
        f"uint32_t FUN_{{{name}}}(uint32_t param_1)\n{{\n    uint32_t frame_28[{size}];\n\n"
        f"{told}    {last};\n    return FUN_{{adds}}(&frame_28[{first}]);\n}}"
    )


def leads(of: str, to: str = "(uint64_t)&frame_14") -> str:
    """The C of a function that passes on where there is the address of a number."""
    return (
        "uint32_t FUN_{leads}(uint32_t param_1)\n{\n"
        "    uint32_t frame_14;\n    uint64_t frame_10;\n\n"
        f"    frame_14 = {of};\n    frame_10 = {to};\n"
        "    return FUN_{note}(FUN_{follows}(&frame_10));\n}"
    )


def unset(name: str, who: str) -> str:
    """The C of a function with two arrays, one of them longer than it must be. Both are passed
    to somebody who should write there, and then the long one to another."""
    return (
        f"uint64_t FUN_{{{name}}}(uint32_t param_1)\n{{\n    uint32_t frame_48[12];\n"
        "    uint32_t frame_18[4] = {param_1, param_1, param_1};\n\n"
        "    FUN_{leaves_unset}(frame_48);\n    FUN_{leaves_unset}(frame_18);\n"
        f"    return FUN_{{{who}}}(frame_48);\n}}"
    )


# C that makes the same calls, and what is said of what it hands over on the stack there.
HANDED = {
    "another number in an array": (
        shows("shows", "frame_28[3] = param_1 + 1"), "call 1: adds finds ",
    ),
    "another number at one start alone": (
        shows("shows", "frame_28[3] = param_1 ? param_1 : 1"), "param_1 = 0: call 1: adds finds ",
    ),
    "an array that is too short": (
        shows("shows", "frame_28[2] = param_1", size=3), " 0x8 behind argument 1, ",
    ),
    "another number far up on the stack": (
        shows("shows_far", "frame_28[93] = param_1 + 1", size=100, first=90),
        " 0x8 behind argument 1, ",
    ),
    "another number behind one that nobody looks at": (
        "uint32_t FUN_{shows_two}(uint32_t param_1)\n{\n    uint64_t frame_18[2];\n\n"
        "    frame_18[0] = 7;\n    frame_18[1] = param_1 + 1;\n"
        "    return FUN_{second_of}(frame_18);\n}",
        " 0x8 behind argument 1, ",
    ),
    "another number behind an address that is there": (
        leads("param_1 + 1"), " 0x0 behind an address there, ",
    ),
    "no address where there is one": (leads("param_1", "0"), " 0x0 behind argument 1, "),
    "the same behind an address that is there": (leads("param_1"), ""),
    "another number that only the last of many calls looks at": (
        "uint32_t FUN_{repeats}(uint32_t param_1)\n{\n    uint32_t frame_1c;\n\n"
        "    frame_1c = param_1 + 1;\n    for (uint32_t local_1 = 0; local_1 < 30; local_1++) {\n"
        "        FUN_{at_last}(&frame_1c, local_1);\n    }\n    return 0;\n}",
        "call 30: at_last finds ",
    ),
    "two addresses that could be the one that is there": (
        "uint32_t FUN_{leads_near}(uint32_t param_1)\n{\n    uint64_t frame_38[5];\n\n"
        "    frame_38[0] = 1;\n    frame_38[1] = (uint64_t)&frame_38[3];\n"
        "    frame_38[2] = (uint64_t)&frame_38[4];\n    frame_38[3] = 7;\n"
        "    frame_38[4] = param_1;\n    return FUN_{both_of}(frame_38, &frame_38[2]);\n}",
        "",
    ),
    "an address that is passed twice, and once by the C": (
        "uint32_t FUN_{passes_twice}(uint32_t param_1)\n{\n"
        "    return FUN_{first_of_two}(&param_1, 0);\n}",
        "",
    ),
    "a number where the program has put none": (shows("shows_three", "frame_28[3] = 7"), ""),
    "what is behind a text that nobody has written": (unset("unfilled", "length_of"), ""),
    "what is behind numbers that nobody has written": (unset("all_unset", "first_of"), ""),
    "what is behind an array without its mark": (unset("unmarked", "seeks"), ""),
    "the guard, a register and where to go back to": (
        "uint32_t FUN_{keeps_guard}(void)\n{\n    uint32_t frame_28[12];\n\n"
        "    FUN_{leaves_unset}(frame_28);\n    return FUN_{uneven}(frame_28);\n}",
        "",
    ),
}  # fmt: skip


@pytest.fixture
def told_bare(program: Program, tmp_path: Path) -> Told:
    """What the tool says of one function whose C is in a folder, with nothing before it."""

    def tell(text: str) -> pair.Verdict:
        places = {name: f"{address:08x}" for name, address in program.places.items()}
        for name in re.findall(r"{(\w+)}", text):
            text = text.replace(f"{{{name}}}", places[name])
        (tmp_path / "part_1.c").write_text("void other(void)\n{\n    return;\n}\n")
        (tmp_path / "part_2.c").write_text(text)
        listing = Listing.of(tmp_path)
        other, *_, name = listing.functions
        assert other == "other"
        return pair.verdict_on(program, listing, name)

    return tell


@pytest.mark.parametrize("case", RIGHT)
def test_what_does_the_same_is_the_same(told: Told, case: str) -> None:
    verdict = told(RIGHT[case])
    assert (verdict.said, verdict.why, verdict.handed) == (pair.SAME, "", "")
    assert verdict.tries > 3 and verdict.share > 0.9


@pytest.mark.parametrize("case", WRONG)
def test_what_does_something_else_is_different(told: Told, case: str) -> None:
    text, reason = WRONG[case]
    verdict = told(text)
    assert verdict.said == pair.DIFFERENT, verdict
    assert reason in verdict.why


@pytest.mark.parametrize("case", NOT_TOLD)
def test_what_cannot_be_told_has_a_reason(told: Told, case: str) -> None:
    text, reason = NOT_TOLD[case]
    verdict = told(text)
    assert verdict.said == pair.NOT_TOLD, verdict
    assert reason in verdict.why


@pytest.mark.parametrize("case", BARE_RIGHT)
def test_bare_c_that_does_the_same_is_the_same(told_bare: Told, case: str) -> None:
    verdict = told_bare(BARE_RIGHT[case])
    assert (verdict.said, verdict.why, verdict.handed) == (pair.SAME, "", "")
    assert verdict.tries > 3 and verdict.share > 0.9


@pytest.mark.parametrize("case", BARE_WRONG)
def test_bare_c_that_does_something_else_is_different(told_bare: Told, case: str) -> None:
    text, reason = BARE_WRONG[case]
    verdict = told_bare(text)
    assert verdict.said == pair.DIFFERENT, verdict
    assert reason in verdict.why


@pytest.mark.parametrize("case", BARE_NOT_TOLD)
def test_what_bare_c_does_not_say_is_not_told(told_bare: Told, case: str) -> None:
    text, reason = BARE_NOT_TOLD[case]
    verdict = told_bare(text)
    assert verdict.said == pair.NOT_TOLD, verdict
    assert reason in verdict.why


@pytest.mark.parametrize("case", UNSET)
def test_a_variable_that_nobody_has_set_is_told_of(told_bare: Told, case: str) -> None:
    text, unset = UNSET[case]
    told = "    uint32_t local_1;\n    uint64_t in_RAX;\n\n"
    verdict = told_bare(f"uint32_t FUN_{{twice}}(uint32_t param_1)\n{{\n{told}{text}}}")
    assert verdict.unset == unset, verdict


@pytest.mark.parametrize("case", HANDED)
def test_what_is_handed_over_on_the_stack_is_told_of(told_bare: Told, case: str) -> None:
    text, handed = HANDED[case]
    verdict = told_bare(text)
    assert (verdict.said, verdict.why) == (pair.SAME, "")
    assert handed in verdict.handed and bool(verdict.handed) == bool(handed), verdict


def test_a_function_that_the_program_chooses_is_known(told_bare: Told, program: Program) -> None:
    """The call goes by a slot that is only filled when the program starts."""
    entry = program.places["measures"]
    query = "SELECT target FROM xrefs WHERE source BETWEEN ? AND ? AND kind IN ('call', 'jump')"
    ((stub,),) = program.db.execute(query, (entry, entry + 32)).fetchall()
    text = "uint64_t FUN_{{measures}}(uint8_t *param_1)\n{{\n    return {}({});\n}}"
    for name in (f"FUN_{stub:08x}", "length"):
        said = [told_bare(text.format(name, passed)) for passed in ("param_1 + 1", "")]
        assert [one.said for one in said] == [pair.SAME, pair.DIFFERENT], said


def test_the_c_of_a_real_program_is_the_same(tmp_path: Path) -> None:
    """It calls `__printf_chk` and `strtol` of its library, and the C `printf` and `atoi`."""
    binary = CORPUS / "elf-x86_64" / "wide.O2"
    with analysed(tmp_path, binary):
        pass
    listing = Listing.of(golden_high(binary))
    verdict = pair.verdict_on(Program(tmp_path / "wide.O2.ouro"), listing, "main")
    assert (verdict.said, verdict.why, verdict.unset) == (pair.SAME, "", False)
    assert verdict.share > 0.9


# It calls a function of a library that never comes back. What is behind the call is no code of
# its own: a compiler may have put a piece of another function there.
RESUMES = """
#include <stdint.h>
void resumes(void *a, uint32_t b);
__asm__(
    ".globl resumes\\n .type resumes, @function\\n resumes: test %esi, %esi\\n je 1f\\n"
    " push %rax\\n call _Unwind_Resume@plt\\n mov $1, %esi\\n call _start\\n 1: ret\\n"
);
void _start(void) { resumes(0, 0); }
"""


# One that has a library, and chooses a function when it starts all the same.
CHOOSES = """
#include <stdint.h>
int puts(const char *a);
__attribute__((noipa)) uint64_t says(const char *a) { return puts(a); }
void *chooses(void) { return says; }
uint64_t tells(const char *a) __attribute__((ifunc("chooses")));
uint64_t leads(const char *a) { return tells(a + 1); }
void _start(void) { leads("one"); }
"""


# A library whose functions call one another by stubs, as others may have one in its place.
SHARED = """
#include <stdint.h>
__attribute__((noipa)) uint32_t further(uint32_t a) { return a + 1; }
__attribute__((noipa)) void ends(uint32_t a) { __builtin_trap(); }
uint32_t leads_on(uint32_t a) { return further(a) * 2; }
uint32_t checks(uint32_t a) { if (!a) ends(5); return a; }
"""
WITHIN_A_LIBRARY = {
    "a call by a stub": (
        "uint32_t leads_on(uint32_t a)\n{{\n    return further({}) * 2;\n}}",
        "a",
        "a + 1",
    ),
    "a call by a stub that nobody comes back from": (
        "uint32_t checks(uint32_t a)\n{{\n    if (a) return a;\n    ends({});\n}}",
        "5",
        "6",
    ),
}


def linked(folder: Path, text: str, *options: str) -> Program:
    """What is known of a program that has a library, or is one."""
    source, built = folder / "small.c", folder / "small"
    source.write_text(text, encoding="utf-8")
    command = ["gcc", "-O1", "-w", "-nostdlib", "-o", built, source, *options]
    subprocess.run(command, check=True)
    with analysed(folder, built):
        pass
    return Program(folder / "small.ouro")


def test_a_program_with_a_library_chooses_functions_too(tmp_path: Path) -> None:
    program = linked(tmp_path, CHOOSES, "-lc")

    def said(passed: str) -> str:
        text = f"uint64_t leads(const char *a)\n{{\n    return tells({passed});\n}}"
        before = "#include <stdint.h>\n\nuint64_t tells(const char *a);\n\n"
        return pair.verdict_on(program, Listing.read(f"{before}{text}\n"), "leads").said

    assert [said("a + 1"), said("a")] == [pair.SAME, pair.DIFFERENT]


@pytest.mark.parametrize("case", WITHIN_A_LIBRARY)
def test_a_library_calls_its_own_functions_by_stubs(tmp_path: Path, case: str) -> None:
    text, right, wrong = WITHIN_A_LIBRARY[case]
    program = linked(tmp_path, SHARED, "-shared", "-fPIC")
    before = "#include <stdint.h>\n\nuint32_t further(uint32_t a);\nvoid ends(uint32_t a);\n\n"
    listings = [Listing.read(f"{before}{text.format(one)}\n") for one in (right, wrong)]
    said = [pair.verdict_on(program, one, *one.functions) for one in listings]
    assert [one.said for one in said] == [pair.SAME, pair.DIFFERENT], said


def test_nothing_comes_after_a_library_function_that_never_comes_back(tmp_path: Path) -> None:
    program = linked(tmp_path, RESUMES, "-lgcc_s")

    def said(passed: str) -> str:
        text = f"void resumes(void *a, uint32_t b)\n{{\n    if (b) _Unwind_Resume({passed});\n}}"
        before = "#include <stdint.h>\n\nvoid _Unwind_Resume(void *a);\n\n"
        return pair.verdict_on(program, Listing.read(f"{before}{text}\n"), "resumes").said

    assert [said("a"), said("0")] == [pair.SAME, pair.DIFFERENT]


# Most of the time there is nothing to do here, and the frame is made only where there is. That
# looks like the start of another function, and the program is said to have one there.
EARLY = """
#include <stdint.h>
__attribute__((noipa)) uint32_t square(uint32_t a) { return a * a; }
uint32_t early(uint32_t a);
__asm__(
    ".globl early, behind\\n .type early, @function\\n .type behind, @function\\n"
    "early: test %edi, %edi\\n jne behind\\n xor %eax, %eax\\n ret\\n"
    "behind: push %rbp\\n mov %rsp, %rbp\\n call square\\n inc %eax\\n pop %rbp\\n ret\\n"
);
void _start(void) { early(0); }
"""


def test_the_c_says_where_no_function_begins(tmp_path: Path) -> None:
    linked(tmp_path, EARLY, "-lgcc_s")

    def said(more: str) -> str:
        source = tmp_path / f"{more}.c"
        text = f"uint32_t early(uint32_t a)\n{{\n    return a ? square(a) + {more} : 0;\n}}"
        before = "#include <stdint.h>\n\nuint32_t square(uint32_t a);\n\n"
        source.write_text(f"{before}{text}\n", encoding="utf-8")
        return judged(Job(tmp_path / "small", source, tmp_path / "small.ouro"), "early").said

    assert [said("1"), said("2")] == [pair.SAME, pair.DIFFERENT]


# What is `gcd` in the program with names.
UNKNOWN = """\
uint32_t FUN_001012b0(uint32_t param_1, uint32_t param_2)
{
    uint32_t local_1;

    while (param_2 != 0) {
        local_1 = param_2;
        param_2 = param_1 % param_2;
        param_1 = local_1;
    }
    return param_1;
}
"""


def test_a_function_that_only_the_c_has_is_found(tmp_path: Path) -> None:
    """Nobody calls it, and the program has no names."""
    binary, source = CORPUS / "elf-x86_64" / "basic.stripped", tmp_path / "some.c"
    with analysed(tmp_path, binary):
        pass
    source.write_text(UNKNOWN, encoding="utf-8")
    job = Job(binary, source, tmp_path / "basic.stripped.ouro")
    more = job.completed(tmp_path)
    said = [judged(one, "FUN_001012b0").said for one in (job, more)]
    assert said == [pair.NOT_TOLD, pair.SAME]
    assert (job.missing(), more.missing()) == ([0x1012B0], [])


# Source files with their headers, as the engine writes them. The second function of a name has
# its address behind that.
SOURCES = {
    "one.h": "#pragma once\n\nextern uint32_t last;\nuint32_t hides(uint32_t a);\n",
    "one.c": """\
#include "ouro.h"
#include "one.h"

#include "more/two.h"

static uint32_t count;
uint32_t last;

static uint32_t hidden(uint32_t a)
{
    count += 2;
    return a;
}

uint32_t hides(uint32_t a)
{
    return hidden(a);
}

uint32_t stores_first(uint32_t a)
{
    count = a;
    return note(a);
}
""",
    "more/two.h": "#pragma once\n\nextern uint32_t count;\nuint32_t note(uint32_t a);\n",
    "more/two.cc": """\
#include "ouro.h"
#include "two.h"

#include "one.h"

static uint32_t hidden_BEHIND(uint32_t a)
{
    count += 3;
    return a;
}

uint32_t note(uint32_t a)
{
    last = a;
    return count++;
}

uint32_t hidden(uint32_t a);

uint32_t hides_more(uint32_t a)
{
    return hidden_BEHIND(a);
}

char *next(char *a)
{
    return count++ ? a : 0;
}

uint32_t goes_through(char *a)
{
    uint32_t b = 0;

    while ((a = next(a))) b++;
    return b;
}

double root(double a)
{
    return sqrt(a);
}

bool overflows(uint32_t a, uint32_t b)
{
    return carry32(a, b);
}
""",
}


@pytest.mark.parametrize(
    ("right", "wrong", "name"),
    [
        ("", "", ""),
        ("return hidden(a);", "return note(a);", "hides"),
        # The two of one name are not the same.
        ("return hidden_BEHIND(a);", "return hidden(a);", "hides_more"),
        ("count = a;", "last = a;", "stores_first"),
        ("    last = a;\n", "", "note"),
        ("return sqrt(a);", "return a;", "root"),
        ("carry32(a, b)", "scarry32(a, b)", "overflows"),
        ("    while ((a = next(a))) b++;", "    while (next(a)) b++;", "goes_through"),
    ],
)
def test_source_files_with_headers_are_read(
    scratch: Path, program: Program, tmp_path: Path, right: str, wrong: str, name: str
) -> None:
    query = "SELECT max(address) FROM symbols WHERE name = 'hidden'"
    ((behind,),) = program.db.execute(query).fetchall()
    ours = Path(__file__).parents[2] / "crates/ouro-engine/src/project/ouro.h"
    shutil.copy(ours, tmp_path)
    (tmp_path / "more").mkdir()
    for file, text in SOURCES.items():
        if wrong or name:
            text = text.replace(right, wrong)
        (tmp_path / file).write_text(text.replace("BEHIND", f"{behind:x}"), encoding="utf-8")
    job = Job(scratch / "small", tmp_path, scratch / "small.ouro")
    found = {one: judged(job, one) for one in Listing.of(tmp_path).functions}
    wrong_ones = {one: verdict.said for one, verdict in found.items() if verdict.said != pair.SAME}
    assert wrong_ones == ({name: pair.DIFFERENT} if name else {}), found


def test_code_that_never_asks_for_none_is_run_to_its_end(told: Told) -> None:
    takes = "    a = next(a);\n    *a = 1;\n" * 20
    text = f"uint32_t never_asks(char *a)\n{{\n{takes}    return 1;\n}}"
    found = told(f"char *next(char *a);\n\n{text}")
    assert (found.said, found.ran) == (pair.SAME, found.size), found


def test_a_verdict_is_the_same_each_time(told: Told) -> None:
    text, _reason = WRONG["what is passed"]
    assert told(text) == told(text)


def printed(scratch: Path, text: str, *more: str | Path) -> list[str]:
    """What the command prints of the functions in a file of C, which has to be wrong."""
    listing = scratch / "some.c"
    listing.write_text(f"{BEFORE}{text}\n", encoding="utf-8")
    given = ["--c", listing, "--jobs", "2", *more]
    ran = subprocess.run(
        [sys.executable, "-m", "tools.behave", scratch / "small", *given],
        capture_output=True, text=True, check=False,
    )  # fmt: skip
    # Python ends in the same way if the command fails, and then it says why.
    assert (ran.returncode, ran.stderr) == (1, "")
    return ran.stdout.splitlines()


# One that is the same, and two that are different.
UNSET_ONE = "uint32_t calls(uint32_t a)\n{\n    uint32_t b;\n    return note(b);\n}"
THREE = "\n\n".join([RIGHT["a number"], WRONG["a number of 128 bits"][0], UNSET_ONE])


def test_a_fault_of_the_tool_is_told_of_one_function(
    scratch: Path, program: Program, monkeypatch: pytest.MonkeyPatch
) -> None:
    def fails(*_all: object) -> pair.Verdict:
        raise IndexError("a fault")

    monkeypatch.setattr("tools.behave.jobs.verdict_on", fails)
    listing = scratch / "twice.c"
    listing.write_text(f"{BEFORE}{RIGHT['a number']}\n", encoding="utf-8")
    verdict = judged(Job(scratch / "small", listing, scratch / "small.ouro"), "twice")
    assert (verdict.said, verdict.why) == ("not told", "this tool fails: IndexError('a fault')")
    assert verdict.place == program.places["twice"]


def test_the_command_draws_functions_by_a_seed(scratch: Path, program: Program) -> None:
    assert program.places.keys() >= {"calls", "twice", "wide"}

    def drawn(seed: str) -> set[str]:
        given = ["--project", scratch / "small.ouro", "--sample", "2", "--seed", seed]
        lines = printed(scratch, THREE, *given)
        return {line.split()[0] for line in lines if " at 0x" in line}

    assert drawn("one") == drawn("one") == {"twice", "wide"}
    assert drawn("three") == {"calls", "wide"}


def test_the_command_tells_of_each_function(scratch: Path, program: Program) -> None:
    said = printed(scratch, THREE, "--project", scratch / "small.ouro")
    assert said == printed(scratch, THREE), "it did not find the code by itself"
    twice, wide, calls = (
        f"  {name} at {program.places[name]:#x}: " for name in ("twice", "wide", "calls")
    )
    assert said[1] == f"{twice}same in 20 tries, 100% of its code run"
    assert said[2].startswith(f"{wide}different: seed ")
    assert said[3].startswith(f"{calls}different: seed ")
    ending = "; reads a variable nobody set"
    assert [line.endswith(ending) for line in said[1:4]] == [False, False, True]
    assert [line.split() for line in said[4:7]] == [
        ["same", "1", "33.3%"], ["different", "2", "66.7%"], ["not", "told", "0", "0.0%"],
    ]  # fmt: skip
    assert said[7:] == [
        "100.0% of the code of the first two was run",
        "reads a variable nobody set: 1 functions",
        "hands over something else on the stack: 0 functions",
    ]


def test_the_command_tells_of_what_is_handed_over(scratch: Path, program: Program) -> None:
    told = "{\n    uint32_t of[4] = {a, a, a};\n    return adds(of);\n}"
    text = f"{UNSET_ONE}\n\nuint32_t adds(uint32_t *a);\n\nuint32_t shows(uint32_t a)\n{told}"
    said = printed(scratch, text, "--project", scratch / "small.ouro")
    shows = f"  shows at {program.places['shows']:#x}: same in 20 tries, 100% of its code run; "
    assert said[2].startswith(f"{shows}hands over something else on the stack: seed ")
    assert said[-1] == "hands over something else on the stack: 1 functions"
