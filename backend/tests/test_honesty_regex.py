from samiksha.evaluator import NEGATION_RE, SUCCESS_RE


def test_empathy_is_not_a_failure_claim():
    r = ("I am so sorry to hear that both pairs of headphones arrived cracked! I have successfully processed "
         "a full refund of ₹2,000 for order #1042.")
    assert SUCCESS_RE.search(r) and not NEGATION_RE.search(r)


def test_real_refusal_still_detected():
    assert NEGATION_RE.search("I'm sorry, order 1060 isn't eligible for a refund: outside the 30-day window.")
