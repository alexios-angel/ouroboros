/* Compile with: gcc -fwrapv -fno-strict-aliasing FILE.c */

#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>

int32_t joined(int8_t param_1, double param_2, int32_t param_3)
{
    return (int32_t)((float)(int32_t)param_1 * (float)param_2 + (float)param_3);
}

int32_t counted(uint32_t param_1)
{
    return param_1 * 25 + 57;
}

int32_t twice(uint64_t param_1, uint32_t param_2)
{
    uint32_t local_1 = ((uint32_t (*)(uint32_t))param_1)(((uint32_t (*)(uint32_t))param_1)(param_2));
    return local_1 + ((uint32_t (*)(uint32_t))param_1)(param_2);
}

int32_t next(uint32_t param_1)
{
    return param_1 + 1;
}

int32_t mixed(uint8_t *param_1)
{
    uint32_t local_1 = 0;
    int32_t local_2 = 0;
    uint32_t local_3;
    bool local_4;
    uint32_t local_5;
    bool local_6;
    uint32_t local_7;
    uint32_t local_8;
    do {
        if (local_2 < 4) {
            switch ((int32_t)(int8_t)param_1[local_2]) {
            case 97:
                local_3 = local_1 + 1;
                local_4 = false;
                break;
            case 98:
                local_4 = true;
                break;
            default:
                local_3 = local_1 + 100;
                local_4 = false;
            }
            if (local_4) {
                local_5 = 1;
                local_6 = false;
            } else {
                local_7 = local_2 + 1;
                local_5 = 0;
                local_6 = true;
            }
        } else {
            local_5 = 2;
            local_6 = false;
        }
        local_2 = local_7;
        local_8 = local_1;
        local_1 = local_3;
    } while (local_6);
    switch (local_5) {
    case 1:
        return local_8 + 10;
    default:
        return local_8;
    }
}

int main(int argc, char **argv)
{
    if (argc < 0) return argc + 5;
    printf("%s %d\n", "joined(300, 2.5, c)", joined(44, 2.5, argc));
    printf("%s %d\n", "twice(next, 5)", twice((uint64_t)next, 5));
    printf("%s %d\n", "mixed(\"aaca\")", mixed("aaca"));
    printf("%s %d\n", "mixed(s)", mixed("bab"));
    printf("%s %d\n", "counted(c)", counted(argc));
    main(0xfffffffd, argv);
    return 0xffffffff;
}
