/* Values that stay on the operand stack from one block to the next:
   a choice used as an argument, a short-circuit test, a loop over an array. */
public class Choice {
    static int larger(int a, int b) {
        return Math.abs(a > b ? a : b);
    }

    static String sign(int n) {
        return "it is " + (n < 0 ? "negative" : n == 0 ? "zero" : "positive");
    }

    static boolean both(int a, int b) {
        return a > 0 && b > 0;
    }

    static long total(int[] values) {
        long sum = 0;
        for (int value : values) {
            sum += value > 0 ? value : -value;
        }
        return sum;
    }

    public static void main(String[] args) {
        System.out.println(larger(3, -7));
        System.out.println(sign(args.length));
        System.out.println(both(1, 2));
        System.out.println(total(new int[] {1, -2, 3}));
    }
}
