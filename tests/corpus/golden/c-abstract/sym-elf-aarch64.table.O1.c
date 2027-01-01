/* Left out as start-up code the C library and the linker add: entry, __libc_csu_init,
   __libc_csu_fini, FUN_01010740, FUN_01010744. */

/* Compile with: gcc -fno-strict-overflow -fno-strict-aliasing FILE.c */

#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>

int32_t say(uint64_t param_1, uint32_t param_2)
{
    return printf("%s %u\n", param_1, param_2);
}

static int32_t masked_part_1(uint32_t param_1, int32_t local_1)
{
    if (local_1 <= 1) {
        if (local_1 == 0) return say((uint64_t)"zero", param_1);
        return say((uint64_t)"one", param_1 + 1);
    }
    if (local_1 != 2) return say((uint64_t)"three", param_1 - 3);
    return say((uint64_t)"two", param_1 << 1);
}

int32_t masked(uint32_t param_1)
{
    int32_t local_1 = param_1 & 0x7;
    if (local_1 <= 3) return masked_part_1(param_1, local_1);
    if (local_1 > 5) {
        if (local_1 != 6) return say((uint64_t)"seven", param_1 % 7);
        return say((uint64_t)"six", param_1 << 6);
    }
    if (local_1 != 4) return say((uint64_t)"five", param_1 / 5);
    return say((uint64_t)"four", param_1 ^ 0x4);
}

int main(int argc, char **argv)
{
    uint32_t local_1 = 0;
    if (argc >= 2) {
        local_1 = atoi(argv[1]);
    }
    masked(local_1);
    return 0;
}
