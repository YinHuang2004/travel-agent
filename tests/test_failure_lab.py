# -*- coding: utf-8 -*-
"""故障实验自身的回归测试：保证 Case Base 可加载且前后对比可重复。"""


def test_failure_case_base_is_unique_and_reproducible():
    from scripts.run_failure_lab import load_cases, run_deterministic_case

    cases = load_cases()
    assert len(cases) >= 3
    assert len({case["case_id"] for case in cases}) == len(cases)

    results = [run_deterministic_case(case) for case in cases]
    assert all(result["passed"] for result in results)


def test_hallucination_case_distinguishes_injected_and_guarded_output():
    from scripts.run_failure_lab import load_cases, run_deterministic_case

    case = next(case for case in load_cases() if case["case_id"] == "hallucination_empty_context")
    result = run_deterministic_case(case)

    assert result["experiment_type"] == "deterministic_fault_injection"
    assert "399元" in result["before"]["answer"]
    assert "399元" not in result["after"]["answer"]
    assert result["guard"]["status"] == "blocked_no_context"
