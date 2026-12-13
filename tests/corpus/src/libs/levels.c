/* Calls zlib through its documented entries, with named constants, linked
   dynamically: the import table names each function. Harmless; ouro only
   reads it. */
#include <stdio.h>
#include <string.h>
#include <zlib.h>

__attribute__((noinline)) static int squeeze(const char *text, unsigned char *out, uLongf *size)
{
    return compress2(out, size, (const Bytef *)text, strlen(text), Z_BEST_COMPRESSION);
}

__attribute__((noinline)) static int finish(z_stream *stream)
{
    int status = deflate(stream, Z_FINISH);
    deflateEnd(stream);
    return status;
}

int main(int argc, char **argv)
{
    unsigned char out[256];
    uLongf size = sizeof out;
    z_stream stream;
    memset(&stream, 0, sizeof stream);
    if (squeeze(argc > 1 ? argv[1] : "ouroboros", out, &size) != Z_OK)
        return 1;
    if (deflateInit(&stream, Z_BEST_SPEED) != Z_OK)
        return 2;
    stream.next_out = out;
    stream.avail_out = sizeof out;
    printf("%lu %d\n", (unsigned long)size, finish(&stream));
    return 0;
}
