/* A plain program with one odd section, to exercise the packing indicators.
 *
 * The section holds pseudo-random bytes from a fixed seed (written by the
 * corpus build), is writable and executable, and has a name a packer leaves.
 * Nothing in it is code and nothing ever reads or runs it.
 */
#include <stdio.h>

__asm__(".section UPX1,\"awx\",@progbits\n"
        ".incbin \"noise.bin\"\n"
        ".text\n");

int main(void)
{
    puts("plain");
    return 0;
}
