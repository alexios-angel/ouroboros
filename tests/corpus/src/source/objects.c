/* Objects of the whole program, and what each of them holds when it starts. */
int printf(const char *format, ...);

struct point { short x; long y; };
struct node { struct node *next; struct point at; const char *name; };
union number { int whole; float real; unsigned char bytes[4]; };

static int doubled(int n) { return 2 * n; }
static int squared(int n) { return n * n; }

extern long numbers[];
int count, limit = 3 * 7 - (1 << 2), under = ~5, asked = !0 + (4 > 3 ? 10 : 20) % 7;
unsigned char bytes[5] = {1, [3] = 0xff, 300 & 255};
char word[] = "a\tb\x41\101\"\\", room[8] = "abc", exact[3] = "xyz";
const char *text = "text"
                   " and more",
           *part = "text and more" + 5;
const double halves[2][2] = {{.5}, {1e3, -2}};
float third = 1 / 3.0;
long numbers[] = {[2] = 7, 8, 9}, *middle = &numbers[2], *past = numbers + 5;
/* Counted from one, as in Fortran. */
long *counted = numbers - 1;
long *turned = &1[numbers], *forward = 3 + numbers;
long apart = sizeof numbers / sizeof *numbers, between = &numbers[4] - &numbers[1];
struct node last = {0, {4, -5}, "last"}, first = {&last, {.y = 1L << 40}, "first"};
struct node *list = &first, **where = &first.next;
struct point *arrow = &(&first)->at, *around = &*&last.at;
#define pairs(name) struct { char one; __typeof__(limit) other; } name
pairs(made) = {'m', _Alignof(struct point) + _Alignof(short)};
long *inside = &first.at.y;
union number one = {1}, half = {.real = .5f};
struct { unsigned low : 3, high : 5; int : 0; signed char rest : 4; } packed = {5, 17, -3};
int (*const steps[])(int) = {doubled, squared, &doubled};
int *unnamed = (int[]){4, 5, 6};
unsigned short cut = 70000;
_Bool truth = 0.25;
extern int later;
extern char **environ;
int wide[] = L"h\u00e9\u4e2dabc", *third_of_wide = wide + 2;
unsigned short pair[] = u"\U0001F600x";
/* Numbers no `int` holds, and one that says something else than its value. */
enum far { NEAR = 1, FAR = 5000000000 } far = FAR;
enum below { BELOW = -1, OVER = 4000000000 } below = BELOW;
enum noted { OLD __attribute__((deprecated)), /** Not so old. */ NEW } noted = NEW;
/* Bits of numbers of different widths in one byte. */
struct { int a : 20; char b : 4; short c : 9; unsigned char d; } shared = {-3, 5, -2, 7};
double endless = 1.0 / 0.0, tenth = 0.1, least = 4.9e-324;
float over = 1e300;
int shifted = 3 << 4 | 256 >> 6;

/* A name of its own in each function, though they are one name in the source. */
int turns(void) {
    static int times, step = 3;
    return times += step;
}

int tens(void) {
    static int times = 100;
    return times *= 10;
}

int nested(void) {
    static int times = 7;
    if (times++) {
        static int times = 50;
        return times += 2;
    }
    return times;
}

int summed(void) {
    extern int later;
    const struct node *at;
    int sum = later;
    for (at = list; at; at = at->next)
        sum += at->at.x + (int)(at->at.y >> 38) + at->name[0];
    return sum;
}

int later = 5;
int later;

int main(int argc, char **argv) {
    int i, sum = 0;
    for (i = 0; i < 5; i++)
        sum = sum * 3 + bytes[i] + numbers[i] + room[i];
    for (i = 0; i < 3; i++)
        sum += steps[i](i + argc) + unnamed[i] + exact[i];
    printf("%d %d %d %d %d\n", count, limit, under, asked, sum);
    printf("%s %s %s %s %d\n", word, text, part, room, (int)sizeof word);
    printf("%f %f %f %f\n", halves[0][0], halves[0][1], halves[1][0] + halves[1][1], third);
    printf("%ld %ld %ld %ld %d\n", *middle, past - middle, counted[4], apart, summed());
    printf("%s %ld %d %d\n", (*where)->name, *inside, one.bytes[0], half.whole);
    printf("%d %d %d %d %d\n", packed.low, packed.high, packed.rest, cut, truth);
    *inside -= argc, count++, *middle = -1, room[1] = 'B', packed.high += 20;
    printf("%ld %ld %s %d %x\n", first.at.y, numbers[2], room, packed.high, wide[1]);
    sum = turns() + tens();
    printf("%d %d %d\n", sum + turns() + tens(), nested() + nested(), environ != 0);
    printf("%d %d %d %d %d\n", wide[2], *third_of_wide, wide[3], pair[0], pair[2]);
    printf("%ld %d %d %d %d\n", (long)far, far > 7, below < 0, noted, (int)sizeof far);
    printf("%d %d %d %d %d\n", shared.a, shared.b, shared.c, shared.d, shifted);
    printf("%f %.17g %.17g %f\n", endless, tenth, least, over);
    printf("%ld %ld %ld %d %d %d\n", *turned, *forward, between, arrow->x, around->x, made.other);
    return count;
}
