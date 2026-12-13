/* Library calls whose effect has to be known to say what the function gives back. */
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

__attribute__((noinline)) int length(void) { return (int)strlen("hello"); }

__attribute__((noinline)) int copied(unsigned x) {
    unsigned char bytes[8];
    memset(bytes, 0, sizeof bytes);
    memcpy(bytes, &x, sizeof x);
    return bytes[0] + bytes[3] + bytes[7];
}

__attribute__((noinline)) int fresh(void) {
    int *p = malloc(sizeof *p);
    int *q = malloc(sizeof *q);
    *p = 1;
    *q = 2;
    int sum = *p + *q;
    free(p);
    free(q);
    return sum;
}

__attribute__((noinline)) int stops(int x) {
    if (x == 7)
        exit(1);
    return x;
}

int main(int argc, char **argv) {
    printf("%d %d %d %d\n", length(), copied((unsigned)argc), fresh(), stops(argc));
    return argv[0] == NULL;
}
