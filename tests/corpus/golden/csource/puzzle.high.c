/* Compile with: gcc -fwrapv -fno-strict-aliasing FILE.c */

#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>

uint64_t left = (uint64_t)"to be, or not to be?\nthat is 2 * 50 * 9.\n";
uint32_t e;
uint32_t n;
uint32_t j;
uint32_t o;
uint32_t y;
uint32_t g;
uint32_t h;
uint8_t small;
uint32_t table[8];
uint32_t v[5] = {3, 0xffffffff, 6, 0, 9};

int32_t next(void)
{
    if ((int32_t)(int8_t)*(uint8_t *)left == 0) return 0xffffffff;
    uint64_t local_1 = left;
    left = local_1 + 1;
    return (int8_t)*(uint8_t *)local_1;
}

int32_t counted(uint32_t param_1)
{
    o++;
    while (param_1 != 0) {
        uint32_t local_1 = next();
        n = local_1 + 1;
        if (local_1 == 0xffffffff) break;
        if ((int32_t)n > 40 && (int32_t)n < 60) {
            o = n == 50;
        } else if (o == 0) {
            uint32_t local_2 = j + 1;
            j = local_2;
            o = local_2;
        }
        e += n == 11;
        y++;
        param_1--;
    }
    j += o == 0 && y != 0;
    printf("%8d%8d%8d\n", e ^ n, j, y);
    return n;
}

int32_t put(uint32_t param_1)
{
    int32_t local_1 = param_1 * 3 + 1;
    j = local_1;
    if (local_1 > 10) {
        puts("more than ten");
    }
    small = (uint8_t)param_1 * 7;
    if ((uint32_t)small == 21) {
        puts("three");
    }
    table[2] = param_1 + j;
    e = table[2] + 1;
    return table[2] * 2 + local_1;
}

int32_t grade(int32_t param_1)
{
    int32_t local_1 = param_1 > 90 ? g + 5 : 4;
    if (param_1 <= 80) {
        local_1 = param_1 > 70 ? 3 : 0;
    }
    g += local_1;
    return local_1 < 1 ? 0xffffffff : local_1 > 4;
}

int32_t within(uint32_t param_1, int32_t param_2)
{
    if (param_1 != 0) {
        if (param_2 > 3) {
            puts("deep");
        } else {
            puts("low");
            param_2 = 1;
        }
    } else {
        puts("none");
        g++;
        param_2 = 9;
    }
    return param_2 + g;
}

int32_t both(int32_t param_1, int32_t param_2)
{
    if (param_1 > 0) {
        int32_t local_1 = param_2 * 2;
        if (local_1 > 5) {
            puts("both");
            g += local_1;
        }
    }
    if (param_2 < param_1) {
        printf("%d\n", param_1);
        g = param_1;
        h++;
    } else {
        puts("less");
        g = param_1;
        h++;
    }
    return g;
}

int32_t again(int32_t param_1, int32_t param_2)
{
    if (param_2 < param_1) {
        g += param_1;
        h = g * 3;
    }
    if (param_1 <= param_2) {
        puts("not more");
        h++;
    }
    if (g == 7) {
        g++;
        puts("seven");
    }
    if (g != 7) {
        puts("now other");
    }
    return g + h;
}

int32_t unless(int32_t param_1, int32_t param_2)
{
    int32_t local_1;
    int32_t local_2;

    if (param_1 > 3) {
        local_1 = next();
        local_2 = param_2 * 2;
    } else {
        local_1 = param_2;
        local_2 = 7;
    }
    if (local_2 < param_2) {
        h = local_1;
    }
    if (param_1 == 1) {
        puts("one");
    } else {
        param_2 = param_2 > 3 ? 8 : 9;
    }
    return param_2 + local_1;
}

int32_t word(uint32_t param_1, int8_t param_2)
{
    uint32_t local_1;

    if (param_1 == 97) {
        puts("a");
        local_1 = 1;
    } else if (param_1 == 98 || param_1 == 99) {
        puts("b or c");
        local_1 = 0;
    } else if (param_1 == 0xfffffffb) {
        g++;
        local_1 = 5;
    } else {
        puts("other");
        h--;
        local_1 = 0;
    }
    if ((int32_t)param_2 == 7) {
        puts("seven");
        return 2;
    }
    if ((int32_t)param_2 == 8) {
        g++;
        return 3;
    }
    if ((int32_t)param_2 != 9) return local_1;
    puts("nine");
    return local_1;
}

int32_t leaves(int32_t param_1)
{
    int32_t local_1 = 0;
    while (param_1 > 0) {
        param_1--;
        int32_t local_2 = next();
        if (local_2 < 0 || local_2 == 113) break;
        if (local_2 == 116) {
            local_1 += 3;
        } else if (local_2 == 111) {
            if (local_1 > 4) continue;
            local_1 *= 2;
        } else {
            local_1 = local_2 == 32 ? local_1 - 1 : local_1 + 100;
        }
        g += local_1;
    }
    return local_1;
}

int32_t summed(uint32_t *param_1, int32_t param_2)
{
    uint32_t local_1 = 0;
    for (int32_t local_2 = 0; local_2 < param_2; local_2++) {
        if ((int32_t)param_1[local_2] <= 0) {
            local_1--;
        } else {
            for (int32_t local_3 = 0; local_3 < (int32_t)param_1[local_2]; local_3++) {
                local_1 = (local_3 & 0x1) != 0 ? local_1 + local_3 : local_1;
            }
            g += local_1;
        }
    }
    return local_1;
}

int main(void)
{
    for (int32_t local_1 = 0; local_1 < 6; local_1++) {
        printf("%d\n", put(local_1));
        printf("%d\n", counted(local_1));
        printf("%d %d %d %d %d\n", e, n, j, o, y);
    }
    for (int32_t local_2 = -2; local_2 < 4; local_2++) {
        for (int32_t local_3 = -1; local_3 < 5; local_3++) {
            printf("%d ", grade(local_2 * 10 + local_3 * 25));
            printf("%d ", within(local_2, local_3));
            printf("%d ", both(local_2, local_3));
            printf("%d ", again(local_2, local_3));
            printf("%d ", unless(local_2, local_3));
            printf("%d %d\n", g, h);
        }
    }
    for (int32_t local_4 = 95; local_4 < 101; local_4++) {
        for (int32_t local_5 = 5; local_5 < 10; local_5++) {
            printf("%d\n", word(local_4, (uint8_t)local_5));
        }
    }
    printf("%d\n", word(0xfffffffb, 7));
    left = (uint64_t)"to o t ooo zz ttttoo go q and so on, to the end of it all";
    for (int32_t local_6 = 0; local_6 < 12; local_6++) {
        printf("%d\n", leaves(local_6));
    }
    printf("%d\n", unless(4, 5));
    printf("%d\n", summed(v, 5));
    printf("%d %d\n", g, h);
    return 0;
}
