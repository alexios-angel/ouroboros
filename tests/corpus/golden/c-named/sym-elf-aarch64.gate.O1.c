uint64_t entry(void)
{
    uint64_t local_1;
    uint64_t stack_0;
    uint8_t stack_8[2147483640];

    local_1 = __libc_start_main((uint64_t)main, stack_0, (uint64_t)stack_8, (uint64_t)__libc_csu_init, (uint64_t)__libc_csu_fini);
    return local_1;
}

/* Gives 1 only when 3x + y is 1000, y is below x and x xor y is 328. */
uint8_t gate(uint32_t x, uint32_t y)
{
    uint8_t local_1;
    uint8_t local_2;

    if (x * 3 + y != 1000) {
        local_1 = 0;
    } else {
        local_1 = (y ^ x) == 328;
    }
    if (!local_1) {
        local_2 = 1;
    } else {
        local_2 = x <= y;
    }
    return !local_2;
}

/* Counts how many of the low eight bits are set. */
uint32_t low_bits(uint32_t value)
{
    unsigned __int128 local_1;
    unsigned __int128 local_2;
    unsigned __int128 local_3;

    local_1 = (unsigned __int128)value << 96 | ((uint96_t)value << 64 | ((uint64_t)value << 32 | value));
    local_2 = NEON_ushl(local_1, ((unsigned __int128)0xfffffffdfffffffe << 64 | 0xffffffff), 4);
    local_3 = NEON_ushl(local_1, ((unsigned __int128)0xfffffff9fffffffa << 64 | 0xfffffffbfffffffc), 4);
    return (uint32_t)((uint8_t)local_2 & 0x1) + (uint32_t)((uint8_t)local_3 & 0x1) + ((uint32_t)((uint64_t)((uint40_t)((uint8_t)(local_2 >> 32) & 0x1) << 32 | (uint32_t)((uint8_t)local_2 & 0x1)) >> 32) + (uint32_t)((uint64_t)((uint40_t)((uint8_t)(local_3 >> 32) & 0x1) << 32 | (uint32_t)((uint8_t)local_3 & 0x1)) >> 32)) + ((uint32_t)((uint96_t)((uint72_t)((uint8_t)(local_2 >> 64) & 0x1) << 64 | (uint64_t)((uint40_t)((uint8_t)(local_2 >> 32) & 0x1) << 32 | (uint32_t)((uint8_t)local_2 & 0x1))) >> 64) + (uint32_t)((uint96_t)((uint72_t)((uint8_t)(local_3 >> 64) & 0x1) << 64 | (uint64_t)((uint40_t)((uint8_t)(local_3 >> 32) & 0x1) << 32 | (uint32_t)((uint8_t)local_3 & 0x1))) >> 64) + ((uint32_t)((unsigned __int128)((uint104_t)((uint8_t)(local_2 >> 96) & 0x1) << 96 | (uint96_t)((uint72_t)((uint8_t)(local_2 >> 64) & 0x1) << 64 | (uint64_t)((uint40_t)((uint8_t)(local_2 >> 32) & 0x1) << 32 | (uint32_t)((uint8_t)local_2 & 0x1)))) >> 96) + (uint32_t)((unsigned __int128)((uint104_t)((uint8_t)(local_3 >> 96) & 0x1) << 96 | (uint96_t)((uint72_t)((uint8_t)(local_3 >> 64) & 0x1) << 64 | (uint64_t)((uint40_t)((uint8_t)(local_3 >> 32) & 0x1) << 32 | (uint32_t)((uint8_t)local_3 & 0x1)))) >> 96)));
}

/* Gives 2 for an even number and 3 for an odd one; 99 cannot happen. */
uint32_t never(uint32_t x)
{
    return (x & 0x1) | 0x2;
}

int main(int param_1, char **param_2)
{
    uint32_t local_1;
    uint32_t local_2;
    uint64_t local_3;
    uint64_t local_4;
    uint8_t local_5;
    uint32_t local_6;
    uint32_t local_7;

    if (param_1 < 2) {
        local_1 = 0;
        local_2 = 0;
    } else {
        local_3 = strtol((char *)*(uint64_t *)((uint64_t)param_2 + 8), 0, 10);
        if (param_1 != 2) {
            local_4 = strtol((char *)*(uint64_t *)((uint64_t)param_2 + 16), 0, 10);
            local_1 = (uint32_t)local_3;
            local_2 = (uint32_t)local_4;
        } else {
            local_1 = (uint32_t)local_3;
            local_2 = 0;
        }
    }
    local_5 = gate(local_1, local_2);
    local_6 = low_bits(local_1);
    local_7 = never(local_1);
    printf("%d %d %d\n", (uint64_t)local_5, (uint64_t)local_6, (uint64_t)local_7);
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

uint64_t FUN_01010754(void)
{
    uint64_t local_1;

    local_1 = ((uint64_t (*)(void))DAT_010208f8)();
    return local_1;
}
