/* Numbers as C converts them: what is widened, what is cut and what keeps its sign. */
int printf(const char *format, ...);

enum size { SMALL = -1, MEDIUM, LARGE = 40 };
typedef unsigned char byte;

/* Each is an int before it is multiplied. */
int widened(signed char a, byte b, unsigned short c) { return a * b - c; }

/* A number without a sign makes one of the same width go without, and no wider one. */
int compared(int a, unsigned b, long c) {
    return (a < b) + 2 * (a < c) + 4 * (b >= c) + 8 * (a == b) + 16 * (a <= 7) + 32 * (c != a);
}

/* What is assigned is cut to its place, and is worth what the place then holds. */
int cut(int value) {
    byte low;
    short half;
    _Bool any = value;
    int kept = low = half = value;
    low += 200;
    half -= 1;
    any++;
    return low + half * 3 + any * 5 + kept * 7;
}

/* A step gives the old number or the new one. */
int stepped(byte up, int down) {
    int first = up++;
    int second = ++up;
    int third = down--;
    int fourth = --down;
    return first + 3 * second + 5 * third + 7 * fourth + 11 * up + 13 * down;
}

/* Bits move with the sign or without it, and past an int only in a wider number. */
long shifted(int a, unsigned b, int by) {
    long wide = a * (1L << 33);
    a >>= by;
    b <<= by;
    return (a >> 3) + (b >> 1) * 3L + (wide >> by) - (~a & 0xff) + (-b >> 28) + (1u << 31);
}

int divided(int a, int b, unsigned c) { return a / b * 100 + a % b - (int)(a / c % 1000); }

/* Every operator that also assigns, on a number narrower than an int. */
int assigned(byte a, int b) {
    a += b, a *= 3, a -= 7, a ^= b;
    a |= 0x11, a &= 0xfd, a <<= 1, a /= 3, a %= 50, a >>= 1;
    return a;
}

double real(float f, int n, unsigned long big) {
    double d = f / 3 + n;
    f *= 1.5f;
    d -= (int)f;
    d += big;
    n *= 2.5;
    if (!(d > f) || f != f)
        d = -d;
    return n ? d / 2 : f;
}

int back(double d, float f) { return (int)(unsigned)d + (byte)(int)d + (long)-f + (d && f); }

/* Only the side that is asked for is worked out. */
int chosen(int a, int b) {
    int c = a ?: b, side = 0;
    a > 2 && (side = b);
    a > 2 || (side = 9);
    c += (a && b) || !c;
    return a > b ? c + side : (b++, side *= 2, b % 5 - c);
}

unsigned long top(unsigned long a, long b) {
    __int128 both = (__int128)b * b;
    return ((unsigned __int128)a * a >> 64) + (unsigned long)(both >> 60);
}

enum size sized(int n) { return n < 0 ? SMALL : n < 40 ? MEDIUM : LARGE; }

int letter(char c) { return c >= 'a' && c <= 'z' ? c - 'a' + 'A' : c == '\n' ? -'\377' : '\\'; }

int main(int argc, char **argv) {
    int i, n;
    for (i = -2; i < 4; i++) {
        n = i * 77 * argc;
        printf("%d %d %d %d\n", widened(n, n, n), compared(n, n, n), compared(-1, i, 1L << 40), cut(n));
        printf("%d %ld %d\n", stepped(n, n), shifted(n, n, i & 3), divided(n, 7, 1000));
        printf("%d %f %d\n", assigned(n, i), real(n, i, argc), back(argc * 1.75, i * 2.5f));
        printf("%d %d %lu\n", chosen(i, argc), chosen(argc, i), top(~0ul - n, -(3L << (i + 40))));
        printf("%d %d %d\n", sized(n), letter('b' + i), letter(argc > 1 ? '\n' : 'A'));
    }
    return (int)sizeof(enum size) + sizeof n + (int)_Alignof(long);
}
