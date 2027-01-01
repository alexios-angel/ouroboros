/* Left out as start-up code the C library and the linker add: entry, __libc_csu_init,
   __libc_csu_fini, FUN_010106e4. */

/* Compile with: gcc -fno-strict-overflow -fno-strict-aliasing FILE.c */

#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <sys/wait.h>
#include <unistd.h>

/* Starts a child process that runs /bin/true, and waits for it. */
int main(void)
{
    uint32_t frame_14;
    uint32_t local_1;
    uint64_t local_2;

    frame_14 = 0;
    local_1 = fork();
    if (local_1 == 0) {
        /* in the child process */
        execl("/bin/true", "true", 0);
        _exit(127);
    } else {
        /* in the parent process */
        waitpid(local_1, (int *)&frame_14, 0);
        printf("child %d\n", (uint64_t)*(uint8_t *)((uint64_t)&frame_14 + 1));
        local_2 = 0;
    }
    return local_2;
}
