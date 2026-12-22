uint64_t entry(void)
{
    uint64_t local_1;
    uint64_t stack_0;
    uint8_t stack_8[2147483640];

    local_1 = __libc_start_main((uint64_t)main, stack_0, (uint64_t)stack_8, (uint64_t)__libc_csu_init, (uint64_t)__libc_csu_fini);
    return local_1;
}

/* Prints a word and a number. */
int32_t say(uint64_t what, uint32_t n)
{
    uint32_t local_1;

    local_1 = printf("%s %u\n", what, (uint64_t)n);
    return local_1;
}

/* Prints a different thing for each value of the low three bits of x. */
int32_t masked(uint32_t x)
{
    int32_t local_1;
    uint32_t local_2;
    uint32_t local_3;
    uint32_t local_4;
    uint32_t local_5;
    uint32_t local_6;
    uint32_t local_7;
    uint32_t local_8;
    uint32_t local_9;
    uint32_t local_10;

    local_1 = x & 0x7;
    if (3 < local_1) {
        if (5 < local_1) {
            if (local_1 != 6) {
                local_2 = say((uint64_t)"seven", x - (((uint32_t)(((uint64_t)x * 0x24924925) >> 32) + ((x - (uint32_t)(((uint64_t)x * 0x24924925) >> 32)) >> 1)) >> 2) * 7);
                local_3 = local_2;
            } else {
                local_4 = say((uint64_t)"six", x << 6);
                local_3 = local_4;
            }
        } else {
            if (local_1 != 4) {
                local_5 = say((uint64_t)"five", (uint32_t)(((uint64_t)x * 0xcccccccd) >> 34));
                local_3 = local_5;
            } else {
                local_6 = say((uint64_t)"four", x ^ 0x4);
                local_3 = local_6;
            }
        }
    } else {
        if (1 < local_1) {
            if (local_1 != 2) {
                local_7 = say((uint64_t)"three", x - 3);
                local_3 = local_7;
            } else {
                local_8 = say((uint64_t)"two", x << 1);
                local_3 = local_8;
            }
        } else {
            if (local_1 != 0) {
                local_9 = say((uint64_t)"one", x + 1);
                local_3 = local_9;
            } else {
                local_10 = say((uint64_t)"zero", x);
                local_3 = local_10;
            }
        }
    }
    return local_3;
}

int main(int param_1, char **param_2)
{
    uint32_t local_1;
    uint64_t local_2;

    if (param_1 < 2) {
        local_1 = 0;
    } else {
        local_2 = strtol((char *)*(uint64_t *)((uint64_t)param_2 + 8), 0, 10);
        local_1 = (uint32_t)local_2;
    }
    masked(local_1);
    return 0;
}

uint64_t __libc_csu_init(uint64_t param_1)
{
    return param_1;
}

void __libc_csu_fini(uint64_t param_1)
{
    return;
}

void FUN_01010740(uint64_t param_1)
{
    return;
}

uint64_t FUN_01010744(void)
{
    uint64_t local_1;

    local_1 = ((uint64_t (*)(void))((uint64_t *)DAT_010208d8)[2])();
    return local_1;
}
