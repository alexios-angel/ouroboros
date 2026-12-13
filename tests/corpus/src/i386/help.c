/* A tiny library for stubs.c to import from, so that program needs no C library. */
int helper(int x)
{
    return x + 1;
}

int other(int x)
{
    return x * 3;
}
