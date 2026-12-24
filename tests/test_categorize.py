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
    # "juan" ⊂ "virement a juan …" daría 100 en token_set_ratio, pero no dice nada de la categoría.
    history = [("Juan", FOOD), ("Virement a Daniela", HOUSING)]
    assert CategorySuggester(history).suggest("Virement a Juan Perez") is None
    assert CategorySuggester(history).suggest("Virement a Daniela") == HOUSING


def test_bank_rules():
    from finora.categorize import rule_category

    assert rule_category("IMPUESTO ITF - LEY 28194") == "Bank fees"
    assert rule_category("*COMMISSIONS COTISATION A UNE OFFRE") == "Bank fees"
    assert rule_category("PAG.T.PROP.VISA.BM") == "Credit card payments"
    assert rule_category("Paiement envoyé par X · Référence : Sent from N26") == "Abono -> Tarjeta"
    assert rule_category("TRAN.CTAS.PROP.BM") == "Abono -> Tarjeta"
    assert rule_category("LIDL 4343") is None


def test_own_name_only_on_transfer_counterparty():
    from finora.categorize import is_own_name

    names = ["Gomez Ruiz", "Ana Gomez"]
    assert is_own_name("Virement a Ana Gomez Ruiz", names)
    assert is_own_name("Virement de M Gomez Ruiz Ana", names)  # cualquier orden
    assert not is_own_name("Virement a Pedro Ruiz", names)
    assert not is_own_name("Gomez Ruiz Store", names)  # no es una transferencia
    assert not is_own_name("Virement a Ana Gomez", [])
