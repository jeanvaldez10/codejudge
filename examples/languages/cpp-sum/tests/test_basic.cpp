#include <iostream>
#include <string>

int add(int a, int b);

int main() {
    int got = add(1, 2);
    std::string outcome = got == 3 ? "passed" : "failed";
    std::cout << "{\"tests\":[{\"nodeid\":\"test_basic::adds\",\"outcome\":\""
              << outcome << "\"}]}";
    return 0;
}
