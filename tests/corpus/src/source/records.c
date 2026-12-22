/* Structures and unions, their members and bits, and how they are handed over. */
int printf(const char *format, ...);

struct pair { int a; long b; };
struct big { int numbers[20]; char name[9]; };
struct flags { unsigned kind : 3; int level : 6; unsigned long id : 40; _Bool set : 1; };
union value { int whole; float real; struct { short low, high; } half; };
struct tree {
    union value value;
    struct tree *side[2];
    struct { int depth; };
};
typedef struct { struct pair in; char c; } holder;

struct pair swapped(struct pair p) {
    long kept = p.a;
    p.a = p.b;
    p.b = kept;
    return p;
}

struct big filled(int n) {
    struct big b = {{n, n + 1, [19] = n * 2}, "big"};
    b.name[0] += n & 1;
    return b;
}

/* A copy of its own is changed, and not what it was copied from. */
int total(struct big b, const struct big *other) {
    int i, sum = b.name[0];
    b.numbers[0] += 1000;
    for (i = 0; i < 20; i++)
        sum += b.numbers[i] - other->numbers[i];
    return sum;
}

unsigned long flagged(struct flags f, int n) {
    f.level = n;
    f.id += n;
    f.kind++;
    f.set |= f.level > 3;
    int back = f.level -= 30;
    /* Compilers do not agree on how wide a sum of bits of a long is. */
    unsigned long id = f.id;
    return id * 100 + f.kind * 10 + f.level + back + f.set;
}

/* One number read as another, and in halves. */
int punned(float f) {
    union value v;
    v.real = f;
    v.half.low = 7;
    return v.whole ^ v.half.high;
}

int deepest(struct tree *t) {
    int left, right;
    if (!t)
        return 0;
    left = deepest(t->side[0]);
    right = deepest(t->side[1]);
    return t->depth = (left > right ? left : right) + 1;
}

/* A member of what a call gives, one of a structure without a name, and one chosen. */
long members(int n) {
    struct pair p = {n, 2}, q = {3, n}, *at = n > 1 ? &p : &q;
    holder h = {p, 'h'}, none = {0};
    holder many[3] = {{{1, 2}, 'x'}, h};
    struct pair r = n & 1 ? p : q;
    at->a += 10, (*at).b *= 2;
    many[2] = many[1];
    many[2].in = swapped(q);
    return swapped(p).b + (struct pair){n, 40}.b + (int[]){5, 6, 7}[n % 3] + r.a + none.in.b +
           many[2].in.a * 3 + many[1].c + (&many[2])[-2].in.b + (&many[2] - many) + q.b;
}

int main(int argc, char **argv) {
    struct tree leaf = {{1}}, other = {{2}, {&leaf}}, root = {{3}, {&leaf, &other}};
    struct flags f = {6, -2, 1ul << 38};
    struct big b = filled(argc);
    int i;
    for (i = -1; i < 4; i++) {
        struct pair p = swapped((struct pair){i, 1L << (33 + i)});
        printf("%d %ld %d %lu ", p.a, p.b, total(filled(i), &b), flagged(f, i * 9));
        printf("%d %ld\n", punned(i * 1.5f), members(i + 2));
    }
    i = deepest(&root);
    printf("%d %d %d %s\n", i, other.depth, root.side[1]->value.whole, b.name);
    return (int)sizeof(struct flags) + sizeof root + sizeof(struct big);
}
