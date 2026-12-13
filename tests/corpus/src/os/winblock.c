/* Reads the Windows thread and process blocks and the page the kernel shares
   with every process, without calling the system library. Harmless. */
#include <intrin.h>

__attribute__((noinline)) void *process_block(void) { return (void *)__readgsqword(0x60); }

__attribute__((noinline)) void *image_base(void) {
    return *(void **)((char *)__readgsqword(0x60) + 0x10);
}

__attribute__((noinline)) unsigned long my_process_id(void) {
    return (unsigned long)__readgsqword(0x40);
}

__attribute__((noinline)) unsigned long major_version(void) {
    return *(volatile unsigned long *)0x7ffe026cULL;
}

int main(void) {
    return (process_block() != 0) + (image_base() != 0) + (my_process_id() != 0) +
           (major_version() >= 6);
}
