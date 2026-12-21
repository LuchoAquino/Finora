"""Ciclo de facturación de una tarjeta de crédito (el "Billing cycle" de Notion).

Regla del cronograma de la Visa BCP: el ciclo cierra el día `closing_day` (10) de cada mes,
pero si ese día cae sábado o domingo, el cierre se adelanta al viernes anterior.
Una compra pertenece al primer cierre que llega en su fecha o después de ella.

En Finora se guarda la fecha de cierre (`statement_date`); el Sheet la muestra como texto.
Los feriados no se consideran: en los cronogramas de 2025 y 2026 ningún cierre cayó en feriado.
"""

from datetime import date, timedelta


def closing_date(year: int, month: int, closing_day: int = 10) -> date:
    """Fecha de cierre del ciclo de ese mes, adelantada al viernes si cae en fin de semana."""
    d = date(year, month, closing_day)
    while d.weekday() >= 5:  # 5 = sábado, 6 = domingo
        d -= timedelta(days=1)
    return d


def statement_date(purchase: date, closing_day: int = 10) -> date:
    """Cierre del ciclo al que pertenece una compra hecha en `purchase`."""
    this_month = closing_date(purchase.year, purchase.month, closing_day)
    if purchase <= this_month:
        return this_month
    year, month = (purchase.year + 1, 1) if purchase.month == 12 else (purchase.year, purchase.month + 1)
    return closing_date(year, month, closing_day)
