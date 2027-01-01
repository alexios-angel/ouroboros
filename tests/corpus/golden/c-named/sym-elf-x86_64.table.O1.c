/* Left out as start-up code the C library and the linker add: _init, FUN_00101020,
   FUN_00101030, FUN_00101040, entry, deregister_tm_clones, register_tm_clones,
   __do_global_dtors_aux, frame_dummy, _fini. */

/* Compile with: gcc -fno-strict-overflow -fno-strict-aliasing FILE.c */

#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>

extern int __printf_chk(int flag, const char *format, ...);

/* Prints a word and a number. */
int32_t say(uint64_t what, uint32_t n)
{
    uint32_t local_1;

    local_1 = __printf_chk(2, "%s %u\n", what, (uint64_t)n);
    return local_1;
}

/* Prints a different thing for each value of the low three bits of x. */
uint64_t masked(uint32_t x)
{
    int32_t local_1;
    uint64_t local_2;
    int32_t local_3;
    int32_t local_4;
    int32_t local_5;
    int32_t local_6;
    int32_t local_7;
    int32_t local_8;
    int32_t local_9;

    switch (x & 0x7) {
    case 0:
        local_1 = say((uint64_t)"zero", x);
        local_2 = (uint64_t)local_1;
        break;
    case 1:
        local_3 = say((uint64_t)"one", x + 1);
        local_2 = (uint64_t)local_3;
        break;
    case 2:
        local_4 = say((uint64_t)"two", x + x);
        local_2 = (uint64_t)local_4;
        break;
    case 3:
        local_5 = say((uint64_t)"three", x - 3);
        local_2 = (uint64_t)local_5;
        break;
    case 4:
        local_6 = say((uint64_t)"four", x ^ 0x4);
        local_2 = (uint64_t)local_6;
        break;
    case 5:
        local_7 = say((uint64_t)"five", (uint32_t)(((uint64_t)x * 0xcccccccd) >> 34));
        local_2 = (uint64_t)local_7;
        break;
    case 6:
        local_8 = say((uint64_t)"six", x << 6);
        local_2 = (uint64_t)local_8;
        break;
    default:
        local_9 = say((uint64_t)"seven", x - ((((x - (uint32_t)(((uint64_t)x * 0x24924925) >> 32)) >> 1) + (uint32_t)(((uint64_t)x * 0x24924925) >> 32)) >> 2) * 7);
        local_2 = (uint64_t)local_9;
    }
    return local_2;
}

int main(int param_1, char **param_2)
{
    uint64_t local_1;
    uint32_t local_2;

    if (1 < param_1) {
        local_1 = strtol((char *)*(uint64_t *)((uint64_t)param_2 + 8), 0, 10);
        local_2 = (uint32_t)local_1;
    } else {
        local_2 = 0;
    }
    masked(local_2);
    return 0;
}
