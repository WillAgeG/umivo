"""Streaming circuit breaker, independent of provider frame boundaries."""
import pytest

from umivo.runtime.providers import StreamFailure, _RepetitionDetector


@pytest.mark.parametrize("unit", [" ", "0", "да", "repeat this sentence. ", "abcde" * 89 + "!", "x" * 2047 + "!"])
@pytest.mark.parametrize("step", [1, 173, 50000])
def test_repeating_suffix_after_normal_output(unit, step):
    detector = _RepetitionDetector()
    data = "Useful output first\n" + unit * (18000 // len(unit) + 1)
    assert any(detector.feed(data[i:i + step]) for i in range(0, len(data), step))


def test_long_code_and_interleaved_independent_calls():
    detector = _RepetitionDetector()
    for i in range(5000):
        assert not detector.feed(f'const value{i} = "repeated boilerplate";\n')
    assert not detector.feed("-" * 4000)
    for index in range(6):
        detector.response_event("response.function_call_arguments.delta",
                                {"output_index": index, "delta": "some long statement\n" * 80})
    detector.response_event("response.created", {})
    detector.response_event("response.function_call_arguments.delta",
                            {"output_index": 0, "delta": "some long statement\n" * 80})


def test_reasoning_loop_despite_interleaved_progress():
    detector = _RepetitionDetector()
    with pytest.raises(StreamFailure, match="repetition_loop"):
        for i in range(300):
            detector.response_event("response.output_text.delta", {"delta": str(i)})
            detector.response_event("response.reasoning_text.delta", {"delta": "reconsider this point "})
