/* A small program that exercises branches, both kinds of switch, a loop,
   calls between methods, a string constant, and the Java machine's own way of
   sharing: a synchronized method, a synchronized block and a second thread. */
public class Shapes {
    static int gcd(int a, int b) {
        while (b != 0) {
            int t = a % b;
            a = b;
            b = t;
        }
        return a;
    }

    static String classify(int n) {
        switch (n) {
            case 0: return "zero";
            case 1: return "one";
            case 2: return "two";
            case 3: return "three";
            default: return "many";
        }
    }

    static int sparse(int n) {
        switch (n) {
            case 10: return 1;
            case 1000: return 2;
            case 100000: return 3;
            default: return 0;
        }
    }

    int side;

    Shapes(int side) {
        this.side = side;
    }

    int area() {
        return side * side;
    }

    int count;

    synchronized void bump() {
        count++;
    }

    int read() {
        synchronized (this) {
            return count;
        }
    }

    public static void main(String[] words) throws InterruptedException {
        Shapes square = new Shapes(gcd(12, 18));
        System.out.println(classify(square.area() % 5));
        System.out.println(sparse(words.length));
        Thread other = new Thread(square::bump);
        other.start();
        other.join();
        System.out.println(square.read());
    }
}
