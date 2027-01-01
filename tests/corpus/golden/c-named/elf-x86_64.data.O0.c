/* Left out as start-up code the C library and the linker add: _init, FUN_00101020,
   FUN_00101030, FUN_00101040, FUN_00101050, entry, deregister_tm_clones, register_tm_clones,
   __do_global_dtors_aux, frame_dummy, _fini. */

/* Compile with: gcc -fno-strict-overflow -fno-strict-aliasing FILE.c */

#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>

uint64_t points[8] = {
    0x200000001, (uint64_t)"a", 0x400000003, (uint64_t)"bb", 0x600000005, (uint64_t)"ccc",
    0x800000007, (uint64_t)"dddd"
};
uint32_t counter;

/* Dot product of two points. */
uint32_t dot(uint64_t p, uint64_t q)
{
    return *(uint32_t *)(q + 4) * *(uint32_t *)(p + 4) + *(uint32_t *)p * *(uint32_t *)q;
}

/* Adds up the lengths of the names in an array of records. */
uint64_t total_name_length(uint64_t items, int32_t count)
{
    int32_t local_1;
    uint64_t local_2;
    uint64_t local_3;

    local_1 = 0;
    local_2 = 0;
    while (local_1 < count) {
        local_3 = strlen((char *)*(uint64_t *)(items + ((uint64_t)local_1 << 4) + 8));
        local_1++;
        local_2 += local_3;
    }
    return local_2;
}

/* Reverses a string in place. */
uint64_t reverse(uint64_t text)
{
    uint64_t local_1;
    uint64_t local_2;
    uint64_t local_3;
    uint64_t local_4;
    uint8_t local_5;
    uint64_t local_6;

    local_1 = strlen((char *)text);
    local_2 = 0;
    while (1) {
        local_3 = local_1 >> 1;
        if (local_2 >= local_3) break;
        local_4 = local_2 + text;
        local_5 = *(uint8_t *)local_4;
        local_6 = text + (local_1 - local_2 - 1);
        *(uint8_t *)local_4 = *(uint8_t *)local_6;
        *(uint8_t *)local_6 = local_5;
        local_2++;
    }
    return local_3;
}

uint32_t add(uint32_t a, uint32_t b)
{
    return b + a;
}

uint32_t sub(uint32_t a, uint32_t b)
{
    return a - b;
}

uint32_t mul(uint32_t a, uint32_t b)
{
    return a * b;
}

/* Calls one of three operations picked from a table of function pointers. */
uint64_t apply(int32_t which, uint32_t a, uint32_t b)
{
    uint64_t frame_28[3];
    uint32_t local_1;
    uint64_t local_2;
    uint64_t local_3;

    frame_28[0] = (uint64_t)add;
    frame_28[1] = (uint64_t)sub;
    frame_28[2] = (uint64_t)mul;
    counter = counter + 1;
    local_1 = (uint32_t)(((uint64_t)which * 0x55555556) >> 32) - (uint32_t)(which >> 31);
    local_2 = frame_28[(uint64_t)(int32_t)(which - (local_1 + local_1 + local_1))];
    local_3 = ((uint64_t (*)(uint64_t, uint64_t, uint64_t, uint64_t))local_2)((uint64_t)a, (uint64_t)b, (uint64_t)b, local_2);
    return local_3;
}

/* The largest of count integers. */
uint32_t max_of(uint64_t values, int32_t count)
{
    int32_t best;
    int32_t i;

    best = *(uint32_t *)values;
    for (i = 1; i < count; i++) {
        if ((int32_t)((uint32_t *)values)[i] > best) {
            best = ((uint32_t *)values)[i];
        }
    }
    return best;
}

int main(int argc, char **argv)
{
    uint64_t frame_58[5];
    uint32_t frame_78[8];
    uint32_t local_1;
    uint32_t local_2;
    uint64_t local_3;
    uint64_t local_4;
    uint32_t local_5;

    frame_58[0] = 0x6f726f626f72756f;
    frame_58[1] = 115;
    frame_58[2] = 0;
    frame_58[3] = 0;
    frame_78[0] = 3;
    frame_78[1] = 9;
    frame_78[2] = 2;
    frame_78[3] = 7;
    frame_78[4] = 11;
    frame_78[5] = 4;
    reverse((uint64_t)frame_58);
    local_1 = counter;
    local_2 = max_of((uint64_t)frame_78, 6);
    local_3 = apply(argc, 6, 7);
    local_4 = total_name_length((uint64_t)points, 4);
    local_5 = dot((uint64_t)points, ((uint64_t)(int32_t)(argc & 0x3) << 4) + (uint64_t)points);
    printf("%s %d %zu %d %d %d\n", frame_58, (uint64_t)local_5, local_4, (uint64_t)(uint32_t)local_3, (uint64_t)local_2, local_1);
    return 0;
}
