/* A jump table whose index is bounded by a mask, not by a comparison. */
#include <stdio.h>
#include <stdlib.h>

__attribute__((noinline)) void say(const char *what, unsigned n) { printf("%s %u\n", what, n); }

__attribute__((noinline)) void masked(unsigned x) {
    switch (x & 7) {
    case 0: say("zero", x); break;
    case 1: say("one", x + 1); break;
    case 2: say("two", x * 2); break;
    case 3: say("three", x - 3); break;
    case 4: say("four", x ^ 4); break;
    case 5: say("five", x / 5); break;
    case 6: say("six", x << 6); break;
    case 7: say("seven", x % 7); break;
    }
}

int main(int argc, char **argv) {
    masked(argc > 1 ? (unsigned)atoi(argv[1]) : 0);
    return 0;
}
