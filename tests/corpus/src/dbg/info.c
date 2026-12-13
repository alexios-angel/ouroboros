/* A tiny program built with debug information, so the DWARF reader has real
   function names, address ranges and typed parameters to recover. Harmless:
   arithmetic and nothing else. */
#include <stdio.h>

int add(int a, int b) { return a + b; }

long scale(long value, int factor) { return value * (long)factor; }

unsigned mix(unsigned char first, unsigned int count) {
    return (unsigned)first * count + 1u;
}

int pick(const char *text, int index) { return text[index]; }

int main(void) {
    printf("%d %ld %u %d\n", add(2, 3), scale(10, 4), mix(7, 9), pick("abc", 1));
    return 0;
}
