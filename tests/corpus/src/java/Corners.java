/* What Java source says in few signs: numbers put in objects and taken out, a `switch` with
   arrows or with a default that is not last, jumps to labels, and sides that are not always
   worked out but do something when they are. */
import java.util.ArrayList;
import java.util.List;

public class Corners {
    static int calls;
    static final int SMALL = 3;
    static StringBuilder log = new StringBuilder("log:");
    int id = next();
    long total = id * 2L;

    static int next() { return ++calls; }
    static boolean note(String s, boolean b) { log.append(s); return b; }

    static int sum(int... all) {
        int s = 0;
        for (int a : all) s += a;
        return s;
    }

    static <T extends Comparable<T>> T most(List<T> all) {
        T best = null;
        for (T each : all) if (best == null || each.compareTo(best) > 0) best = each;
        return best;
    }

    static int boxes(List<Integer> all) {
        Integer total = 0;
        for (int each : all) total += each;
        total <<= 1;
        Boolean odd = total % 2 != 0;
        return odd ? -total : total;
    }

    static int lazy(int[] a, int i) {
        int n = 0;
        while (i < a.length && a[i++] != 0) n++;
        boolean b = n > 1 || i++ > 0;
        int c = b ? n++ : --n;
        return n * 100 + i * 10 + c;
    }

    static String day(int d) {
        String s = "";
        switch (d) {
            case 1, 7 -> s += "end";
            case SMALL -> { s += "mid"; s += 'w'; }
            default -> s = null;
        }
        return s + d;
    }

    static int fall(char c) {
        int n = 0;
        switch (c) {
            case 'a': n++;
            case 'b': n += 10; break;
            default: n = -1; break;
            case 'c': case 'd': n = 7;
        }
        return n;
    }

    static int walk(int n) {
        int found = 0, i = 0;
        rows:
        while (i < n) {
            i++;
            int j = 0;
            do {
                j++;
                if (j == i) continue rows;
                if (j % 4 == 3) continue;
                switch (j) { case 5: continue rows; case 6: break rows; }
                found += j;
            } while (j < n);
        }
        return found;
    }

    static int twice(int n) {
        int all = 0;
        for (int i = 0; i < n; i++) all += i;
        for (long i = n; i > 0; i -= 2) all += i;
        { byte i = (byte) n; all += i; }
        { String i = "x" + n; all += i.length(); }
        return all;
    }

    static int shifts(int x, long y) {
        x >>>= 3;
        x <<= y;
        short s = (short) x;
        s >>>= 1;
        s += 1.75;
        char c = 'a';
        c += 2;
        c++;
        y ^= x;
        return s + c + (int) (y >>> 40) + ~x + -s;
    }

    static int steps(int[] a) {
        int i = 0;
        a[i++] = i++;
        a[i] = i = 0;
        a[i] += i++ + a[i];
        return a[0] * 100 + a[1] * 10 + a[2] + i;
    }

    int tenth() { id = 10; return 5; }
    static int called() { calls = 10; return 5; }
    static int first(int[] a) { a[0] = 10; return 5; }

    /* What the left side calls changes what the right side reads. */
    static int order(int[] a) {
        Corners c = new Corners();
        c.id = c.tenth() + c.id;
        calls = called() * calls;
        a[0] = first(a) | a[0];
        int i = 0;
        a[i] = i++ + a[i];
        return c.id * 10000 + calls * 100 + a[0];
    }

    static String joined(Object o, int a, char b) {
        String s = null;
        s += o;
        return s + a + b + (a + b) + 1 + 2 + (o == null ? 'n' : a) + -a + (char) (b + 1);
    }

    static double mixed(Object o, float f) {
        double d = (Integer) o;
        d /= 2;
        long l = (int) o;
        return d + l / 2 + f * 2 + 1e-3 + 0x10 + 1_000;
    }

    static String known(Object o) {
        if (!(o instanceof String s) || s.isEmpty()) {
            return o instanceof Integer i && i > 5 ? "many" : "none";
        }
        return s + s.length();
    }

    public static void main(String[] args) {
        Corners first = new Corners(), second = new Corners();
        System.out.println(first.id + " " + first.total + " " + second.id + " " + second.total);
        System.out.println(sum() + sum(1) + sum(1, 2, 3) + sum(new int[] {4, 5}));
        List<Integer> all = new ArrayList<>();
        for (int i = 0; i < 5; i++) all.add(i * 3 % 7);
        System.out.println(most(all) + " " + boxes(all) + " " + all);
        System.out.println(lazy(new int[] {1, 2, 0, 4}, 0) + " " + lazy(new int[] {0}, 0));
        System.out.println(day(1) + day(3) + day(7) + day(9));
        for (char c = 'a'; c < 'f'; c++) System.out.print(fall(c) + " ");
        System.out.println(walk(9) + " " + walk(4) + " " + twice(7));
        System.out.println(shifts(-100, 3L) + " " + steps(new int[] {5, 6, 7}));
        System.out.println(joined(null, 3, 'x') + joined("o", -3, 'y') + "\u00e9\t\"\\");
        System.out.println(mixed(7, 1.5f) + " " + order(new int[] {1, 2}));
        boolean b = note("1", false) && note("2", true) || note("3", true) ^ note("4", true);
        System.out.println(b + " " + (note("5", true) ? note("6", b) : note("7", b)) + log);
        System.out.println(known("abc") + known("") + known(9) + known(null) + known(2));
        System.out.println(String.format("%d %s %c", 5, "five", 'v') + Math.max(1, 2L));
    }
}
