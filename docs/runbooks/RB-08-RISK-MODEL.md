# RB-08: problem with the Risk Service or its model

Money is safe in all these cases. Without the Risk Service, small transfers pass and larger ones wait for a person (FR-08.6). Without a model, the rules decide alone.

**Alerts:** `RiskFallbackActive`, `RiskModelFails`, `RiskScoreDrift`

## Signs

| Sign | Meaning |
|---|---|
| `risk_fallback_total` rises | The Risk Service does not answer. `docker compose ps risk`, then its log, then `docker compose restart risk` |
| `risk_model_failures_total` rises | The model gives no score. The rules decide alone |
| `risk_review_decisions_total{decision="APPROVE", by="model"}` is much larger than `REJECT` | The model stops too many honest people |
| `feature_psi` above 0.25 for a number | Transfers differ from those of the training. The scores mean less than they did |
| Log line "the model cannot be used" | The file is not the registered one, or it needs other features |

## Take the model out, or go back to an earlier one

1. Open **Operations → Risk models** as an analyst.
2. To go back: **Activate** on the earlier model. To work with the rules alone: **Retire** on the active one. Give the reason, it goes to the audit log.
3. Check it: the next assessment has the other `model_version`, or `RULES_ONLY`. No restart is needed.

Without the web application, with the token of an analyst:

```bash
curl -X POST "$API/risk/models/$VERSION/retire" -H "Authorization: Bearer $TOKEN" -H 'Content-Type: application/json' -d '{"reason": "Stops too many transfers"}'
```

## After it

- Transfers that wait for a review stay there. Decide them as usual.
- Transfers that passed while the service was away are assessed later by themselves (`kind = RESCORE`).
- Numbers that changed for good need a new training: [ml/README.md](../../ml/README.md). The new model starts on trial.
