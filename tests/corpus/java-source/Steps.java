/* A small class for reading Java source where there is no Java: `Steps.json` is its tree. */
public class Steps {
    static final int LIMIT = 3;
    static int made = 1;
    int[] held = {1, 2};

    int walk(int by) {
        int n = 0;
        outer:
        for (int one : held) {
            for (int i = one; i < 9; i += by) {
                if (i % LIMIT == 0) continue outer;
                n += i;
            }
        }
        return n;
    }

    static boolean last(String s) { return s != null && s.charAt(s.length() - 1) == 'x'; }
}
