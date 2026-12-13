/* Virtualization: each function appears twice, once written plainly and
   once as bytecode for a small made-up machine that an interpreter runs.
   The interpreter's own control flow (fetch, decode, dispatch) says nothing
   of the function's; that is in the bytecode. Both compute the same thing.
   Harmless: arithmetic and nothing else. */
#include <stdio.h>
#include <stdlib.h>

/* The machine has four registers. An instruction is an opcode byte and its
   operand bytes; a jump's last operand is a signed distance from the
   instruction after it. */
enum {
    OP_MOVI, /* reg, value:  reg = value */
    OP_MOV,  /* to, from:    to = from */
    OP_ADD,  /* to, from:    to += from */
    OP_SUB,  /* to, from:    to -= from */
    OP_MUL,  /* to, from:    to *= from */
    OP_MOD,  /* to, from:    to %= from */
    OP_JZ,   /* reg, distance: jump when reg is zero */
    OP_JMP,  /* distance */
    OP_RET,  /* reg: give back reg */
};

/* Runs bytecode. Registers 0 and 1 start as the two arguments. */
__attribute__((noinline)) unsigned vm_run(const unsigned char *ip, unsigned a, unsigned b) {
    unsigned r[4] = {a, b, 0, 0};
    for (;;) {
        switch (*ip++) {
            case OP_MOVI:
                r[ip[0] & 3] = ip[1];
                ip += 2;
                break;
            case OP_MOV:
                r[ip[0] & 3] = r[ip[1] & 3];
                ip += 2;
                break;
            case OP_ADD:
                r[ip[0] & 3] += r[ip[1] & 3];
                ip += 2;
                break;
            case OP_SUB:
                r[ip[0] & 3] -= r[ip[1] & 3];
                ip += 2;
                break;
            case OP_MUL:
                r[ip[0] & 3] *= r[ip[1] & 3];
                ip += 2;
                break;
            case OP_MOD:
                r[ip[0] & 3] %= r[ip[1] & 3];
                ip += 2;
                break;
            case OP_JZ: {
                unsigned value = r[ip[0] & 3];
                int distance = (signed char)ip[1];
                ip += 2;
                if (value == 0)
                    ip += distance;
                break;
            }
            case OP_JMP:
                ip += 1 + (signed char)ip[0];
                break;
            case OP_RET:
                return r[ip[0] & 3];
            default:
                return 0;
        }
    }
}

/* The greatest common divisor, written as an ordinary loop. */
__attribute__((noinline)) unsigned plain_gcd(unsigned a, unsigned b) {
    while (b != 0) {
        unsigned t = a % b;
        a = b;
        b = t;
    }
    return a;
}

/* The same, as bytecode. The number before each line is its offset. */
const unsigned char code_gcd[] = {
    /*  0 */ OP_JZ,  1, 14, /* to 17 */
    /*  3 */ OP_MOV, 2, 0,
    /*  6 */ OP_MOD, 2, 1,
    /*  9 */ OP_MOV, 0, 1,
    /* 12 */ OP_MOV, 1, 2,
    /* 15 */ OP_JMP, (unsigned char)-17, /* to 0 */
    /* 17 */ OP_RET, 0,
};

__attribute__((noinline)) unsigned virt_gcd(unsigned a, unsigned b) {
    return vm_run(code_gcd, a, b);
}

/* A short chain of steps, written plainly. */
__attribute__((noinline)) unsigned plain_steps(unsigned x) {
    unsigned r = x + 1;
    r = r * 3;
    r = r - 7;
    return r;
}

const unsigned char code_steps[] = {
    /*  0 */ OP_MOVI, 1, 1,
    /*  3 */ OP_ADD,  0, 1,
    /*  6 */ OP_MOVI, 1, 3,
    /*  9 */ OP_MUL,  0, 1,
    /* 12 */ OP_MOVI, 1, 7,
    /* 15 */ OP_SUB,  0, 1,
    /* 18 */ OP_RET,  0,
};

__attribute__((noinline)) unsigned virt_steps(unsigned x) {
    return vm_run(code_steps, x, 0);
}

/* A loop that runs a fixed number of times, written plainly. */
__attribute__((noinline)) unsigned plain_triple(unsigned x) {
    unsigned r = 0;
    for (unsigned i = 3; i != 0; i--)
        r += x;
    return r;
}

const unsigned char code_triple[] = {
    /*  0 */ OP_MOVI, 1, 0,
    /*  3 */ OP_MOVI, 2, 3,
    /*  6 */ OP_MOVI, 3, 1,
    /*  9 */ OP_JZ,   2, 8, /* to 20 */
    /* 12 */ OP_ADD,  1, 0,
    /* 15 */ OP_SUB,  2, 3,
    /* 18 */ OP_JMP,  (unsigned char)-11, /* to 9 */
    /* 20 */ OP_RET,  1,
};

__attribute__((noinline)) unsigned virt_triple(unsigned x) {
    return vm_run(code_triple, x, 0);
}

int main(int argc, char **argv) {
    unsigned a = argc > 1 ? (unsigned)atoi(argv[1]) : 48, b = (unsigned)argc * 36;
    printf("%u %u %u %u %u %u\n", plain_gcd(a, b), virt_gcd(a, b), plain_steps(a),
           virt_steps(a), plain_triple(a), virt_triple(a));
    return 0;
}
