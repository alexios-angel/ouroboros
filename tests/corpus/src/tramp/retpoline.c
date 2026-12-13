/* A call through a pointer, built so that the compiler routes it through a
 * retpoline thunk (-mindirect-branch=thunk) instead of calling the register.
 */
#include <stdio.h>

__attribute__((noinline)) int twice(int x) { return x * 2; }

__attribute__((noinline)) int apply(int (*function)(int), int x) { return function(x) + 1; }

int main(int argc, char **argv) {
    (void)argv;
    printf("%d\n", apply(twice, argc));
    return 0;
}
