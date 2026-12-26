/* Numbers of every type, how one becomes another, and calls that the type of what is passed
   picks among several methods of one name. */
public class Kinds {

    static byte low(int x) { return (byte) x; }
    static short mid(int x) { return (short) (x >> 4); }
    static char letter(int x) { return (char) ('a' + x % 26); }
    static boolean odd(long x) { return (x & 1L) != 0; }
    static long wide(int x) { return x * 3L + 0x7fffffffffL; }
    static long high(int x) { return (long) x << 40; }
    static long product(int x, int y) { return (long) x * y; }
    static long cut(int x, int y) { return x * y; }
    static long turned(int x) { return -(long) x; }
    static int rotate(int x, int n) { return x << n | x >>> 32 - n; }
    static long shift(long x, int n) { return x >>> n ^ x >> n; }
    static byte share(byte b, int n) { b /= n; return b; }
    static float half(float x) { return x / 2f; }
    static double ratio(int x, int y) { return (double) x / y; }

    static int hash(String s) {
        int h = 17;
        for (int i = 0; i < s.length(); i++) h = h * 31 + s.charAt(i);
        return h;
    }

    static double power(double x, int n) {
        double r = 1;
        for (; n > 0; n--) r *= x;
        return r;
    }

    static String kind(Object o) {
        if (o == null) return "null";
        if (o instanceof String) return "string " + ((String) o).length();
        if (o instanceof Integer && (Integer) o > 10) return "big";
        if (o instanceof int[]) return "ints";
        return o.getClass().getSimpleName();
    }

    static int compare(double a, double b) { return a < b ? -1 : a > b ? 1 : a == b ? 0 : 9; }
    static boolean within(float x) { return x >= 1f && x <= 2f; }
    static boolean outside(double x) { return !(x > 1 && x < 2); }

    static int pick(byte b) {
        switch (b) {
            case -3: return 5;
            case 1:
            case 2: return 10;
            case 100: return 20;
            default: return -1;
        }
    }

    static int day(String s) {
        switch (s) {
            case "mon": return 1;
            case "tue": return 2;
            default: return 0;
        }
    }

    static byte[] bytes(int n) {
        byte[] made = new byte[n];
        for (int i = 0; i < n; i++) made[i] = (byte) (i * 37);
        return made;
    }

    static void show(byte b) { System.out.println("byte " + b); }
    static void show(char c) { System.out.println("char " + c); }
    static void show(int i) { System.out.println("int " + i); }
    static void show(long l) { System.out.println("long " + l); }
    static void show(boolean b) { System.out.println("boolean " + b); }
    static void show(double d) { System.out.println("double " + d); }

    public static void main(String[] args) {
        System.out.println(low(300) + " " + mid(0x12345678) + " " + letter(29) + " " + odd(7));
        System.out.println(wide(-5) + " " + high(3) + " " + turned(Integer.MIN_VALUE));
        System.out.println(product(1 << 20, 1 << 20) + " " + cut(1 << 20, 1 << 12));
        System.out.println(rotate(0x80000001, 4) + " " + shift(-1L << 40, 7));
        System.out.println(share((byte) 100, 256) + " " + share((byte) 100, -7));
        System.out.println(half(3) + " " + ratio(1, 8) + " " + power(1.5, 5) + " " + hash("hello"));
        System.out.println(kind(null) + kind("abc") + kind(11) + kind(3) + kind(new int[2]));
        System.out.println(compare(1, 2) + " " + compare(2, 1) + " " + compare(1, 1));
        System.out.println(compare(Double.NaN, 1) + " " + within(1.5f) + " " + within(Float.NaN));
        System.out.println(outside(1.5) + " " + outside(Double.NaN));
        System.out.println(pick((byte) 2) + " " + pick((byte) -3) + " " + pick((byte) 9));
        System.out.println(day("mon") + day("tue") + day("wed"));
        int sum = 0;
        for (byte b : bytes(10)) sum += b;
        System.out.println(sum);
        show((byte) 5);
        show('x');
        show(7);
        show(7L);
        show(true);
        show(1.25);
        show((byte) args.length);
        show((char) (args.length + 65));
    }
}
