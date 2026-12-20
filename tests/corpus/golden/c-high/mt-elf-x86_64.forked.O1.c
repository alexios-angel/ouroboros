/* Left out as start-up code the C library and the linker add: _init, FUN_00101020,
   FUN_00101030, FUN_00101040, FUN_00101050, FUN_00101060, FUN_00101070, FUN_00101080, entry,
   deregister_tm_clones, register_tm_clones, __do_global_dtors_aux, frame_dummy, _fini. */

int main(void)
{
    uint8_t frame_14[4];

    *(uint32_t *)frame_14 = 0;
    uint32_t local_1 = fork();
    if (local_1 == 0) {
        /* in the child process */
        execl("/bin/true", "true", 0);
        return _exit(127);
    }
    /* in the parent process */
    waitpid((uint64_t)local_1, frame_14, 0);
    __printf_chk(2, "child %d\n", *(uint8_t *)(frame_14 + 1));
    return 0;
}
