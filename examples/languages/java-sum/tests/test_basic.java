public class test_basic {
    public static void main(String[] args) {
        int got = Solution.add(1, 2);
        if (got != 3) {
            System.out.println("{\"tests\":[{\"nodeid\":\"test_basic::adds\",\"outcome\":\"failed\",\"message\":\"got " + got + "\"}]}");
            return;
        }
        System.out.println("{\"tests\":[{\"nodeid\":\"test_basic::adds\",\"outcome\":\"passed\"}]}");
    }
}
