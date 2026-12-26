/* Truths, which the machine keeps as the numbers 0 and 1, beside numbers that are only ever
   0 or 1 as well. */
public class Truths {
    static int calls;
    static boolean[] all = new boolean[3];
    boolean field;

    static boolean yes() { calls++; return true; }
    static boolean no() { calls += 10; return false; }
    static boolean flip(boolean a, boolean b) { return a ^ b; }
    static boolean either(boolean a, boolean b) { return a | b & !a; }
    static boolean both(int a, int b, int c) { return a < b & b < c; }

    static boolean stored(int a, int b) {
        boolean x = a < b | b == 3;
        boolean y = !x;
        return x ^ y ? a > 0 : y;
    }

    static int counted(int[] a) {
        boolean seen = false;
        int n = 0;
        for (int v : a) {
            if (seen && v == 0) n++;
            if (v < 0) seen = true;
        }
        return seen ? n : -1;
    }

    static int number(int a) {
        int flag = 0;
        if (a > 3) flag = 1;
        return flag + 2;
    }

    static int masked(int bits, boolean on) {
        int mask = on ? 1 : 0;
        return bits & mask;
    }

    static boolean same(boolean a, int b) { return a == b > 0; }

    static boolean toggles(int n) {
        boolean on = false;
        for (int i = 0; i < n; i++) on ^= true;
        return on;
    }

    static boolean parity(int n) {
        boolean odd = false;
        while (n-- > 0) odd = !odd;
        return odd;
    }

    static int lazy(boolean a, boolean b) {
        return (a || yes() ? 1 : 0) + (b && no() ? 1 : 0);
    }

    static char grade(int n) {
        char c = 'F';
        if (n > 90) c = 'A';
        else if (n > 80) c = 'B';
        return c;
    }

    static int digits(String s) {
        int n = 0;
        for (char c : s.toCharArray()) if (c >= '0' && c <= '9') n = n * 10 + (c - '0');
        return n;
    }

    void set(int x) {
        field = x > 0;
        all[1] = field;
        all[2] = x == 9;
    }

    boolean flip() { return field = !field; }

    public static void main(String[] args) {
        System.out.println(flip(true, false) + " " + either(false, true));
        System.out.println(both(1, 2, 3) + " " + both(1, 3, 2) + " " + stored(1, 2));
        System.out.println(stored(-1, -2) + " " + stored(5, 3));
        System.out.println(counted(new int[] {0, -1, 0, 4, 0}) + " " + counted(new int[] {0, 1}));
        System.out.println(number(4) + number(1) * 10 + " " + masked(7, true) + masked(7, false));
        System.out.println(same(true, 1) + " " + same(false, 1) + " " + toggles(3) + toggles(4));
        System.out.println(parity(5) + " " + parity(6));
        Truths t = new Truths();
        t.set(9);
        System.out.println(t.flip() + " " + t.flip() + " " + all[0] + all[1] + all[2]);
        System.out.println(lazy(false, true) + lazy(true, false) + " " + calls);
        System.out.println(grade(95) + "" + grade(85) + grade(5) + " " + digits("a1b23"));
    }
}
