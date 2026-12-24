"""The numbers that a risk model sees (Blueprint 10.1), defined once for training and for the Risk Service.

`Past` holds exact sums about the time before a transfer. The Risk Service gets it from its database and training gets
it from `stream`. Both give it to `vector`, so a model never meets numbers that were calculated in another way.
"""

from typing import Final

from risk_features.past import Past, vector
from risk_features.stream import Stream, Transfer

__all__ = ["FEATURES", "FEATURE_VERSION", "Past", "Stream", "Transfer", "vector"]

# Changes with every definition below. A model works only with the version that it was trained with
FEATURE_VERSION: Final = "2"
FEATURES: Final = (
    "amount_log",
    "tx_count_1h",
    "tx_count_24h",
    "amount_sum_24h",
    "avg_amount_30d",
    "amount_deviation",
    "new_recipient",
    "failed_attempts_1h",
    "account_age_days",
    "days_since_last_tx",
    "hour_sin",
    "hour_cos",
    "hour_rarity",
    "pass_through_ratio",
    "recipient_in_degree_24h",
)
