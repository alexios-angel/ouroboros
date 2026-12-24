/* Compile with: gcc -fwrapv -fno-strict-aliasing FILE.c */

#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>

uint32_t numbers[8] = {3, 1, 4, 1, 5, 9, 2, 6};

int32_t hashed(uint8_t *param_1)
{
    uint32_t local_1 = 7;
    while ((int32_t)(int8_t)*param_1 != 0) {
        int8_t local_2 = *param_1;
        local_1 = (local_1 * 31) ^ ((int32_t)local_2 * (int32_t)local_2);
        param_1++;
    }
    return local_1;
}

int32_t first(uint8_t *param_1)
{
    while ((int32_t)(int8_t)*param_1 == 32) {
        param_1++;
    }
    int8_t local_1 = *param_1;
    return (int32_t)local_1 * 2 + (uint32_t)((int32_t)local_1 % 7);
}

int32_t halved(int32_t param_1)
{
    uint32_t local_1 = 0;
    int32_t local_2 = 1;
    while (param_1 > (int32_t)(local_2 + 1)) {
        local_2++;
        int32_t local_3 = local_2;
        while ((uint32_t)(local_3 % 2) == 0) {
            local_1 += local_3;
            local_3 = local_3 / 2;
        }
    }
    return local_1 * 100 + local_2;
}

int32_t before(uint32_t *param_1, int32_t param_2, uint32_t param_3)
{
    uint32_t local_1 = 0;
    for (int32_t local_2 = 0; local_2 < param_2 && param_1[local_2] != param_3; local_2++) {
        uint32_t local_3 = param_1[local_2];
        local_1 += local_3 * local_3;
    }
    return local_1;
}

int32_t enough(uint32_t param_1, int32_t param_2)
{
    int32_t local_1 = 0;
    while (param_2 >= (int32_t)(param_1 * param_1)) {
        local_1 += param_1 * param_1;
        if ((int32_t)(param_2 * 2) < local_1) break;
        param_1++;
    }
    return local_1 * 100 + param_1;
}

int32_t pairs(int32_t param_1)
{
    uint32_t local_1 = 0;
    int32_t local_2 = 0;
    int32_t local_3 = (uint32_t)((int32_t)(param_1 * param_1 + param_1 * 7) / 3) - (uint32_t)(param_1 % 5) * 2 + (param_1 ^ 0x15);
    while (local_3 > local_2) {
        local_2++;
        local_1 += (uint32_t)(local_3 / local_2);
    }
    return local_1 * 10 + local_3;
}

int main(void)
{
    printf("%d %d\n", hashed("loops"), hashed(""));
    printf("%d %d\n", first("  two"), first(""));
    printf("%d %d %d\n", halved(12), halved(3), halved(0));
    printf("%d %d %d\n", before(numbers, 8, 9), before(numbers, 8, 7), before(numbers, 0, 3));
    printf("%d %d %d\n", enough(1, 100), enough(9, 100), enough(11, 100));
    printf("%d %d\n", pairs(4), pairs(9));
    return 0;
}
