/* Left out as start-up code the C library and the linker add: _init, FUN_00101020,
   FUN_00101030, FUN_00101040, FUN_00101050, FUN_00101060, FUN_00101070, entry,
   deregister_tm_clones, register_tm_clones, __do_global_dtors_aux, frame_dummy, _fini. */

/* Compile with: gcc -fno-strict-overflow -fno-strict-aliasing FILE.c */

#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

extern int __printf_chk(int flag, const char *format, ...);

/* Gives the length of the word hello. */
uint64_t length(void)
{
    uint64_t local_1;

    local_1 = strlen("hello");
    return local_1;
}

/* Adds the lowest and the highest byte of x. */
uint32_t copied(uint32_t x)
{
    return (uint32_t)(uint8_t)x + (x >> 24);
}

/* Stores 1 and 2 in two new blocks and adds them. */
uint64_t fresh(void)
{
    uint64_t local_1;
    uint64_t local_2;

    local_1 = (uint64_t)malloc(4);
    local_2 = (uint64_t)malloc(4);
    *(uint32_t *)local_1 = 1;
    *(uint32_t *)local_2 = 2;
    free((void *)local_1);
    free((void *)local_2);
    return 3;
}

/* Gives x back, and ends the program when x is 7. */
uint64_t stops(uint32_t x)
{
    uint64_t local_1;

    if (x == 7) {
        exit(1);
    } else {
        local_1 = (uint64_t)x;
    }
    return local_1;
}

int main(int param_1, char **param_2)
{
    uint64_t local_1;
    uint64_t local_2;
    uint32_t local_3;
    uint64_t local_4;

    local_1 = stops(param_1);
    local_2 = fresh();
    local_3 = copied(param_1);
    local_4 = length();
    __printf_chk(2, "%d %d %d %d\n", (uint64_t)(uint32_t)local_4, (uint64_t)local_3, (uint64_t)(uint32_t)local_2, (uint64_t)(uint32_t)local_1);
    return *(uint64_t *)param_2 == 0;
}
