from codejudge.api.github import commit_state


def test_fail_verdict_is_a_failure_status():
    assert commit_state("fail", 80, None) == "failure"


def test_pass_without_threshold_is_success():
    assert commit_state("pass", 40, None) == "success"
    assert commit_state("pass_with_warnings", 49, None) == "success"


def test_threshold_fails_a_low_or_unset_score():
    assert commit_state("pass", 69.9, 70) == "failure"
    assert commit_state("pass", None, 70) == "failure"
    assert commit_state("incomplete", None, 70) == "failure"
    assert commit_state("pass", 70, 70) == "success"
