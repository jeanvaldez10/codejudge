package solution

import "testing"

func TestAdd(t *testing.T) {
    if Add(1, 2) != 3 {
        t.Fatalf("Add(1, 2) = %d", Add(1, 2))
    }
}
