/* Left out as start-up code the C library and the linker add: entry, __libc_csu_init,
   __libc_csu_fini, FUN_01010740, FUN_01010744. */

uint64_t masked(uint32_t param_1)
{
    int32_t local_1 = param_1 & 0x7;
    if (local_1 > 3) {
        if (local_1 > 5) {
            if (local_1 != 6) return printf("seven");
            return printf("six");
        }
        if (local_1 != 4) return printf("five");
        return printf("four");
    }
    if (local_1 > 1) {
        if (local_1 != 2) return printf("three");
        return printf("two");
    }
    if (local_1 != 0) return printf("one");
    return printf("zero");
}

int main(int argc, char **argv)
{
    uint32_t local_1;

    if (argc < 2) {
        local_1 = 0;
    } else {
        local_1 = strtol(argv[1], 0, 10);
    }
    masked(local_1);
    return 0;
}
