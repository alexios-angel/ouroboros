/* Control-flow flattening: each function appears twice, once written
   plainly and once with its control flow flattened into a state machine
   that a dispatcher loop drives. Both compute the same thing. Harmless:
   arithmetic and nothing else. */
#include <stdio.h>
#include <stdlib.h>

/* The greatest common divisor, written as an ordinary loop. */
__attribute__((noinline)) unsigned plain_gcd(unsigned a, unsigned b) {
    while (b != 0) {
        unsigned t = a % b;
        a = b;
        b = t;
    }
    return a;
}

/* The same, flattened: a state variable picks the next block each turn. */
__attribute__((noinline)) unsigned flat_gcd(unsigned a, unsigned b) {
    unsigned t = 0;
    int state = 0;
    while (state != -1) {
        switch (state) {
            case 0:
                state = (b != 0) ? 1 : 2;
                break;
            case 1:
                t = a % b;
                a = b;
                b = t;
                state = 0;
                break;
            case 2:
                state = -1;
                break;
        }
    }
    return a;
}

/* A short chain of steps, written plainly. */
__attribute__((noinline)) int plain_steps(int x) {
    int r = x + 1;
    r = r * 3;
    r = r - 7;
    return r;
}

/* The same, flattened with no branch inside any state. */
__attribute__((noinline)) int flat_steps(int x) {
    int r = 0;
    int state = 0;
    while (state != -1) {
        switch (state) {
            case 0:
                r = x + 1;
                state = 1;
                break;
            case 1:
                r = r * 3;
                state = 2;
                break;
            case 2:
                r = r - 7;
                state = -1;
                break;
        }
    }
    return r;
}

int main(int argc, char **argv) {
    unsigned a = argc > 1 ? (unsigned)atoi(argv[1]) : 48, b = (unsigned)argc * 36;
    printf("%u %u %d %d\n", plain_gcd(a, b), flat_gcd(a, b), plain_steps((int)a),
           flat_steps((int)a));
    return 0;
}
