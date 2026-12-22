/* Compile with: gcc -fwrapv -fno-strict-aliasing FILE.c */

#define _GNU_SOURCE
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <unistd.h>

int32_t doubled(uint32_t param_1);
int32_t squared(uint32_t param_1);

extern uint8_t unnamed_5f5c003603c8[12];
uint64_t numbers[5] = {0, 0, 7, 8, 9};
uint32_t count;
uint32_t limit = 17;
uint32_t under = 0xfffffffa;
uint32_t asked = 4;
uint8_t bytes[5] = {1, 0, 0, 255, 44};
uint64_t word = 0x5c224141620961;
uint64_t room = 0x636261;
uint8_t exact[3] = "xyz";
uint64_t text = (uint64_t)"text and more";
uint64_t part = (uint64_t)"and more";
float third = 0.33333334;
uint64_t middle = (uint64_t)numbers + 16;
uint64_t past = (uint64_t)numbers + 40;
uint64_t counted = (uint64_t)numbers + -8;
uint64_t turned = (uint64_t)numbers + 8;
uint64_t forward = (uint64_t)numbers + 24;
uint64_t apart = 5;
uint64_t between = 3;
uint64_t last[4] = {0, 4, 0xfffffffffffffffb, (uint64_t)"last"};
uint64_t first[4] = {(uint64_t)last, 0, 0x10000000000, (uint64_t)"first"};
uint64_t list = (uint64_t)first;
uint64_t where = (uint64_t)first;
uint64_t arrow = (uint64_t)first + 8;
uint64_t around = (uint64_t)last + 8;
uint64_t made = 0xa0000006d;
uint64_t inside = (uint64_t)first + 16;
uint32_t one = 1;
uint32_t half = 0x3f000000;
uint64_t packed = 0xd0000008d;
uint64_t steps[3] = {(uint64_t)doubled, (uint64_t)squared, (uint64_t)doubled};
uint64_t unnamed = (uint64_t)unnamed_5f5c003603c8;
uint16_t cut = 0x1170;
uint8_t truth = 1;
uint32_t later = 5;
uint32_t wide[7] = {104, 233, 0x4e2d, 97, 98, 99};
uint64_t third_of_wide = (uint64_t)wide + 8;
uint64_t pair = 0x78de00d83d;
uint64_t far = 0x12a05f200;
uint64_t below = 0xffffffffffffffff;
uint32_t noted = 1;
uint64_t shared = 0x701fe005ffffd;
uint64_t endless = 0x7ff0000000000000;
double tenth = 0.1;
double least = 5e-324;
uint32_t over = 0x7f800000;
uint32_t shifted = 52;
uint32_t times;
uint32_t step = 3;
uint32_t tens_times = 100;
uint32_t nested_times = 7;
uint32_t nested_nested_times = 50;
uint8_t unnamed_5f5c003603c8[12] = {4, 0, 0, 0, 5, 0, 0, 0, 6};

int32_t doubled(uint32_t param_1)
{
    return param_1 * 2;
}

int32_t squared(uint32_t param_1)
{
    return param_1 * param_1;
}

int32_t turns(void)
{
    uint32_t local_1 = times + step;
    times = local_1;
    return local_1;
}

int32_t tens(void)
{
    uint32_t local_1 = tens_times * 10;
    tens_times = local_1;
    return local_1;
}

int32_t nested(void)
{
    uint32_t local_1 = nested_times;
    nested_times = local_1 + 1;
    if (local_1 == 0) return nested_times;
    uint32_t local_2 = nested_nested_times + 2;
    nested_nested_times = local_2;
    return local_2;
}

int32_t summed(void)
{
    uint32_t local_1 = later;
    uint64_t local_2 = list;
    while (local_2 != 0) {
        local_1 += (int32_t)(int16_t)*(uint16_t *)(local_2 + 8) + (uint32_t)((int64_t)*(uint64_t *)(local_2 + 16) >> 38) + (int32_t)(int8_t)*(uint8_t *)*(uint64_t *)(local_2 + 24);
        local_2 = *(uint64_t *)local_2;
    }
    return local_1;
}

int main(int argc, char **argv)
{
    uint32_t local_1 = 0;
    for (int32_t local_2 = 0; local_2 < 5; local_2++) {
        local_1 = local_1 * 3 + (uint32_t)*(uint8_t *)((int64_t)local_2 + (uint64_t)bytes) + (uint32_t)numbers[local_2] + (int32_t)(int8_t)*(uint8_t *)((int64_t)local_2 + (uint64_t)&room);
    }
    for (int32_t local_3 = 0; local_3 < 3; local_3++) {
        uint32_t local_4 = ((uint32_t (*)(uint32_t))steps[local_3])(local_3 + argc);
        local_1 += local_4 + ((uint32_t *)unnamed)[local_3] + (int32_t)(int8_t)*(uint8_t *)((int64_t)local_3 + (uint64_t)exact);
    }
    printf("%d %d %d %d %d\n", count, limit, under, asked, local_1);
    printf("%s %s %s %s %d\n", &word, text, part, &room, 8);
    printf("%f %f %f %f\n", 0.5, 0.0, 1000.0 + -2.0, (double)third);
    printf("%ld %ld %ld %ld %d\n", *(uint64_t *)middle, (int64_t)(past - middle) / 8, *(uint64_t *)(counted + 32), apart, summed());
    printf("%s %ld %d %d\n", *(uint64_t *)(*(uint64_t *)where + 24), *(uint64_t *)inside, *(uint8_t *)&one, half);
    printf("%d %d %d %d %d\n", *(uint32_t *)&packed & 0x7, (*(uint32_t *)&packed >> 3) & 0x1f, (int8_t)(((uint8_t *)&packed)[4] << 4) >> 4, cut, truth);
    uint64_t *local_5 = (uint64_t *)inside;
    *local_5 -= (int64_t)argc;
    count++;
    *(uint64_t *)middle = 0xffffffffffffffff;
    ((uint8_t *)&room)[1] = 66;
    *(uint32_t *)&packed = (*(uint32_t *)&packed & 0xffffff07) | (((((*(uint32_t *)&packed >> 3) & 0x1f) + 20) & 0x1f) << 3);
    printf("%ld %ld %s %d %x\n", first[2], numbers[2], &room, (*(uint32_t *)&packed >> 3) & 0x1f, wide[1]);
    uint32_t local_6 = turns();
    uint32_t local_7 = tens();
    uint32_t local_8 = turns();
    uint32_t local_9 = tens();
    uint32_t local_10 = nested();
    uint32_t local_11 = nested();
    printf("%d %d %d\n", local_6 + local_7 + local_8 + local_9, local_10 + local_11, (uint64_t)environ != 0);
    printf("%d %d %d %d %d\n", wide[2], *(uint32_t *)third_of_wide, wide[3], *(uint16_t *)&pair, ((uint16_t *)&pair)[2]);
    printf("%ld %d %d %d %d\n", far, far > 7, (int64_t)below < 0, noted, 8);
    printf("%d %d %d %d %d\n", (int32_t)(*(uint32_t *)&shared << 12) >> 12, (int8_t)((uint8_t *)&shared)[2] >> 4, (int16_t)(((uint16_t *)&shared)[2] << 7) >> 7, ((uint8_t *)&shared)[6], shifted);
    printf("%f %.17g %.17g %f\n", *(double *)&endless, tenth, least, (double)*(float *)&over);
    printf("%ld %ld %ld %d %d %d\n", *(uint64_t *)turned, *(uint64_t *)forward, between, (int16_t)*(uint16_t *)arrow, (int16_t)*(uint16_t *)around, ((uint32_t *)&made)[1]);
    return count;
}
