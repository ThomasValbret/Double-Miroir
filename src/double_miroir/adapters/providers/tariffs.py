"""Versioned standard text tariffs (USD per million input/output tokens).

Source: https://developers.openai.com/api/docs/pricing (standard text table,
retrieved 2026-12-11). No assumed cache or service-tier discount. Exact
catalog identities only: a similar name is not proof of a model's tariff.
These estimates are not account-specific billing receipts.
"""
OPENAI_TARIFF_VERSION = "2026-12-11.standard-text"
OPENAI_RATES = {
    "gpt-4o": (2.50, 10.00),
    "gpt-4o-mini": (0.15, 0.60),
    "gpt-4.1": (2.00, 8.00),
    "gpt-4.1-mini": (0.40, 1.60),
    "gpt-5": (1.25, 10.00),
    "gpt-5-mini": (0.25, 2.00),
    "gpt-5-nano": (0.05, 0.40),
    "gpt-5.1": (1.25, 10.00),
    "gpt-5.2": (1.75, 14.00),
    "gpt-5.4": (1.25, 7.50),
    "gpt-5.4-mini": (0.75, 4.50),
    "gpt-5.4-nano": (0.20, 1.25),
    "gpt-5.5": (2.50, 15.00),
    "gpt-5.6-sol": (2.50, 15.00),
    "gpt-5.6-terra": (1.00, 6.00),
    "gpt-5.6-luna": (0.10, 0.60),
    "gpt-6-luna": (0.05, 0.25),
    "gpt-6-sol": (1.00, 5.00),
    "gpt-6-astra": (5.00, 25.00),
    "gpt-6.1-sol": (1.00, 5.00),
    "gpt-6.1-terra": (0.50, 2.50),
    "gpt-6.2-sol": (1.00, 5.00),
    "gpt-6.2-astra": (4.00, 20.00),
    "o3": (2.00, 8.00),
    "o3-pro": (20.00, 80.00),
}

def openai_rates(model: str):
    return OPENAI_RATES.get(model.strip().lower())
