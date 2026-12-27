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


def test_transfers_only_take_exact_history():
    # "juan" ⊂ "transfer to juan …" would give 100 in token_set_ratio, but says nothing about the category.
    history = [("Juan", FOOD), ("Transfer to Daniela", HOUSING)]
    assert CategorySuggester(history).suggest("Transfer to Juan Perez") is None
    assert CategorySuggester(history).suggest("Transfer to Daniela") == HOUSING


def test_bank_rules():
    from finora.categorize import rule_category

    assert rule_category("IMPUESTO ITF - LEY 28194") == "Bank fees"
    assert rule_category("*COMMISSIONS COTISATION A UNE OFFRE") == "Bank fees"
    assert rule_category("PAG.T.PROP.VISA.BM") == "Credit card payments"
    assert rule_category("Paiement envoyé par X · Référence : Sent from N26") == "Own transfer"
    assert rule_category("TRAN.CTAS.PROP.BM") == "Own transfer"
    assert rule_category("LIDL 4343") is None


def test_own_name_only_on_transfer_counterparty():
    from finora.categorize import is_own_name

    names = ["Gomez Ruiz", "Ana Gomez"]
    assert is_own_name("Transfer to Ana Gomez Ruiz", names)
    assert is_own_name("Transfer from M Gomez Ruiz Ana", names)  # any order
    assert not is_own_name("Transfer to Pedro Ruiz", names)
    assert not is_own_name("Gomez Ruiz Store", names)  # not a transfer
    assert not is_own_name("Transfer to Ana Gomez", [])
