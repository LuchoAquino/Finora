from finora.categorize import CategorySuggester, key

FOOD, GROCERIES, TRANSPORT, HOUSING = 1, 2, 3, 4
HISTORY = [
    ("Lidl", FOOD),
    ("Lidl", FOOD),
    ("Lidl - Heladitos", GROCERIES),
    ("Carrefour", FOOD),
    ("Metro", TRANSPORT),
    ("Ticket Metro - Carlos", TRANSPORT),
    ("Carrefour - Limpieza", HOUSING),
]


def test_key_drops_details_after_dash_and_accents():
    assert key("Ticket Metro - Carlos") == "ticket metro"
    assert key("Café Crème") == "cafe creme"


def test_exact_history_wins_by_majority():
    assert CategorySuggester(HISTORY).suggest("lidl") == FOOD


def test_fuzzy_match_for_similar_description():
    assert CategorySuggester(HISTORY).suggest("Carrefour City") == FOOD


def test_unknown_description_has_no_suggestion():
    assert CategorySuggester(HISTORY).suggest("Netflix") is None


def test_empty_history():
    assert CategorySuggester([]).suggest("Lidl") is None


def test_order_puts_star_first_then_most_used():
    s = CategorySuggester(HISTORY)
    assert s.order([FOOD, GROCERIES, TRANSPORT, HOUSING], starred=TRANSPORT) == [TRANSPORT, FOOD, GROCERIES, HOUSING]
