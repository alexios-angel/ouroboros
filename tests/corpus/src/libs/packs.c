/* Compresses its own arguments with zlib, linked in statically and stripped,
   so the library is in the file with no names. Harmless; ouro only reads it. */
#include <stdio.h>
#include <string.h>
#include <zlib.h>

int main(int argc, char **argv) {
    unsigned char out[256];
    uLongf size = sizeof out;
    const char *text = argc > 1 ? argv[1] : "ouroboros";
    if (compress(out, &size, (const Bytef *)text, strlen(text)) != Z_OK)
        return 1;
    printf("%lu\n", (unsigned long)size);
    return 0;
}
