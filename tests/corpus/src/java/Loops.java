/* Loops that are left from the middle, from two deep, or by a test at the end, and arrays
   and texts gone over by them. */
import java.util.ArrayList;
import java.util.List;

public class Loops {

    static int primes(int limit) {
        int found = 0;
        outer:
        for (int n = 2; n < limit; n++) {
            for (int d = 2; d * d <= n; d++) {
                if (n % d == 0) continue outer;
            }
            found++;
        }
        return found;
    }

    static int firstNegative(int[][] rows) {
        int at = -1;
        search:
        for (int i = 0; i < rows.length; i++) {
            for (int j = 0; j < rows[i].length; j++) {
                if (rows[i][j] < 0) {
                    at = i * 100 + j;
                    break search;
                }
            }
        }
        return at;
    }

    static String placed(int[][] rows, int wanted) {
        StringBuilder out = new StringBuilder();
        int i;
        found:
        {
            for (i = 0; i < rows.length; i++) {
                for (int cell : rows[i]) {
                    if (cell == wanted) break found;
                }
            }
            out.append("not ");
        }
        out.append("in row ");
        if (i > 0) out.append(i);
        out.append('.');
        return out.toString();
    }

    static String collatz(long n) {
        StringBuilder out = new StringBuilder();
        do {
            out.append(n).append(' ');
            n = (n & 1) == 0 ? n / 2 : 3 * n + 1;
        } while (n != 1);
        return out.append('1').toString();
    }

    static int binary(int[] sorted, int key) {
        int low = 0, high = sorted.length - 1;
        while (low <= high) {
            int mid = (low + high) >>> 1;
            if (sorted[mid] < key) low = mid + 1;
            else if (sorted[mid] > key) high = mid - 1;
            else return mid;
        }
        return -(low + 1);
    }

    static double mean(double[] values) {
        double sum = 0;
        for (double value : values) sum += value;
        return values.length == 0 ? Double.NaN : sum / values.length;
    }

    static int bits(int x) {
        int n = 0;
        while (x != 0) {
            x &= x - 1;
            n++;
        }
        return n;
    }

    static List<String> words(String text) {
        List<String> found = new ArrayList<>();
        int start = -1;
        for (int i = 0; i <= text.length(); i++) {
            boolean letter = i < text.length() && Character.isLetter(text.charAt(i));
            if (letter && start < 0) start = i;
            if (!letter && start >= 0) {
                found.add(text.substring(start, i));
                start = -1;
            }
        }
        return found;
    }

    static void sort(int[] a) {
        for (int i = 1; i < a.length; i++) {
            int v = a[i], j = i - 1;
            while (j >= 0 && a[j] > v) {
                a[j + 1] = a[j];
                j--;
            }
            a[j + 1] = v;
        }
    }

    public static void main(String[] args) {
        int[][] rows = {{1, 2}, {3, -4, 5}, {-1}};
        System.out.println(primes(100) + " " + firstNegative(rows));
        System.out.println(firstNegative(new int[][] {{1, 2}, {3}}));
        System.out.println(placed(rows, 5) + placed(rows, 2) + placed(rows, 9));
        System.out.println(collatz(27).length());
        int[] a = {5, 3, 9, -2, 7, 0};
        sort(a);
        for (int v : a) System.out.print(v + " ");
        System.out.println(binary(a, 7) + " " + binary(a, 4));
        System.out.println(mean(new double[] {1.5, 2.5, 4}) + " " + mean(new double[0]));
        System.out.println(bits(0xf0f1) + " " + bits(-1));
        System.out.println(words("the quick, brown fox; 42 jumps!"));
    }
}
