/* Objects: constructors that call one another, fields set while they are read, a list gone
   along, a map, arrays of arrays, and an exception that is thrown. */
import java.util.HashMap;
import java.util.Iterator;
import java.util.Map;

public class Things {
    static int made;
    static Map<String, Integer> counts = new HashMap<>();
    static long[] table = {1L, 10L, 100L};
    private int value;
    private Things next;
    protected final String name;

    Things(String name, int value) {
        this.name = name;
        this.value = value;
        made++;
    }

    Things(String name) { this(name, 5); }

    Things add(Things other) {
        other.next = this;
        return other;
    }

    int total() {
        int sum = 0;
        for (Things at = this; at != null; at = at.next) sum += at.value;
        return sum;
    }

    int bump() { return value++ + ++value; }

    static int count(String word) {
        Integer old = counts.get(word);
        counts.put(word, old == null ? 1 : old + 1);
        return counts.get(word);
    }

    static String join(Map<String, Integer> all) {
        String out = "";
        for (Iterator<Map.Entry<String, Integer>> it = all.entrySet().iterator(); it.hasNext(); ) {
            Map.Entry<String, Integer> each = it.next();
            out += each.getKey() + "=" + each.getValue() + ";";
        }
        return out;
    }

    static void swap(int[] a, int i, int j) {
        int t = a[i];
        a[i] = a[j];
        a[j] = t;
    }

    static void permute(int[] a, int k, StringBuilder out) {
        if (k == a.length) {
            for (int v : a) out.append(v);
            out.append(' ');
            return;
        }
        for (int i = k; i < a.length; i++) {
            swap(a, k, i);
            permute(a, k + 1, out);
            swap(a, k, i);
        }
    }

    static int check(int x) {
        if (x < 0) throw new IllegalArgumentException("negative: " + x);
        return x;
    }

    static long sums(int which) {
        long all = 0;
        for (int i = 0; i < table.length; i++) all += i == which ? table[i] : -table[i];
        table[0] += all;
        table[1]++;
        return all;
    }

    public static void main(String[] args) {
        Things a = new Things("a", 3), b = new Things("b");
        System.out.println(a.add(b).total() + " " + made + " " + a.name + b.name);
        System.out.println(a.bump() + " " + a.value);
        System.out.println(count("x") + count("x") + count("y") + join(counts));
        StringBuilder out = new StringBuilder();
        permute(new int[] {1, 2, 3}, 0, out);
        System.out.println(out);
        System.out.println(sums(1) + " " + sums(2) + " " + table[0] + " " + table[1]);
        int[][] grid = new int[3][4];
        grid[1][2] = 7;
        System.out.println(grid.length + " " + grid[1].length + " " + grid[1][2]);
        System.out.println(new int[2][].length + " " + check(args.length));
        check(-4);
    }
}
