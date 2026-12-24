from finora.llm import resolve_text_method

METHODS = {"N26": "EUR", "BNP Paribas": "EUR", "BCP": "PEN", "BCP Crédito": "USD", "Efectivo": "EUR"}


def test_keeps_exact_llm_method():
    assert resolve_text_method("N26", "kebab 12 n26", METHODS) == "N26"


def test_matches_llm_method_ignoring_case_and_accents():
    assert resolve_text_method("n26", None, METHODS) == "N26"
    assert resolve_text_method("bcp credito", None, METHODS) == "BCP Crédito"


def test_falls_back_to_text_when_llm_gives_nothing():
    # El caso real: un audio transcrito con el medio pegado a un punto.
    assert resolve_text_method(None, "Oye, kebab 12 euros N26.", METHODS) == "N26"


def test_no_text_fallback_for_multi_movement_messages():
    assert resolve_text_method(None, None, METHODS) is None
