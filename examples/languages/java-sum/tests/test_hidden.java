public class test_hidden {
    public static void main(String[] args) {
        int got = Solution.add(-5, 5);
        String outcome = got == 0 ? "passed" : "failed";
        System.out.println("{\"tests\":[{\"nodeid\":\"test_hidden::cancels\",\"outcome\":\"" + outcome + "\"}]}");
    }
}
