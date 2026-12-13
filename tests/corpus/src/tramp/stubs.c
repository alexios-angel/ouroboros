/* Stubs that only pass control on, each written out so its shape is fixed.
 *
 * `triple` and `square` are the real functions. The three `slot_` stubs are a
 * table of jumps like the one an incremental linker makes. The build takes
 * the names of `slot_square` and `slot_chain` out of the file, as such a
 * table has none; `slot_triple` keeps its name. `mov_stub` builds its target
 * in a register and `push_stub` pushes it and returns; `slot_chain` goes to
 * `mov_stub`, a chain of two. `shift_stub` changes its argument on the way,
 * so it is a function and not a trampoline. `ring_a` and `ring_b` go to each other, and
 * `detoured` starts with a jump into writable memory. Those three are reached
 * only when the program is given a hundred arguments.
 */
#include <stdio.h>

__attribute__((noinline)) int triple(int x) { return x * 3 + 1; }
__attribute__((noinline)) int square(int x) { return x * x; }

int slot_triple(int);
int slot_square(int);
int slot_chain(int);
int mov_stub(int);
int push_stub(int);
int shift_stub(int);
int ring_a(int);
int ring_b(int);
int detoured(int);

char landing[16];

__asm__(
    ".text\n"
    ".type slot_triple,@function\n"
    "slot_triple: jmp triple\n"
    ".type slot_square,@function\n"
    "slot_square: jmp square\n"
    ".type slot_chain,@function\n"
    "slot_chain: jmp mov_stub\n"
    ".type mov_stub,@function\n"
    "mov_stub: movabs $triple, %rax\n"
    "    jmp *%rax\n"
    ".type push_stub,@function\n"
    "push_stub: push $triple\n"
    "    ret\n"
    ".type shift_stub,@function\n"
    "shift_stub: add $1, %edi\n"
    "    jmp triple\n"
    ".type ring_a,@function\n"
    "ring_a: jmp ring_b\n"
    ".type ring_b,@function\n"
    "ring_b: jmp ring_a\n"
    ".type detoured,@function\n"
    "detoured: jmp landing\n"
    "    ret\n");

int main(int argc, char **argv) {
    (void)argv;
    int total = slot_triple(argc) + slot_square(argc) + slot_chain(argc);
    total += mov_stub(argc) + push_stub(argc) + shift_stub(argc);
    if (argc > 100)
        total += ring_a(argc) + ring_b(argc) + detoured(argc);
    printf("%d\n", total);
    return 0;
}
