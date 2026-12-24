# The risk model

Date: 2026-12-25. Model `gb-84ae95f0`, numbers of version 2, made by [model.yml](../../.github/workflows/model.yml) with seed 1. Two machines made the same file, byte for byte.

**Result: gradient boosting passed the gate. On transfers it had never seen, it stops 98.6% of the fraudulent ones and 1.6% of the honest ones. The rules alone stop 51.2% and 0.4%. It starts on trial and decides nothing until an analyst activates it.**

**These transfers are invented.** The same program made the training and the test data, with five kinds of fraud that follow fixed patterns. Real fraud changes and hides. The numbers prove that the method and the software work. They do not predict the quality for a real bank.

## Data

1,038,151 transfers of 20,000 accounts in 180 days, about 1% fraudulent.

| Part | Days | Transfers | Fraudulent |
|---|---|---|---|
| Training | first 70% | 559,108 | 6,351 |
| Validation | next 15% | 171,274 | 1,871 |
| Test | last 15% | 166,871 | 1,834 |

20% of the accounts never appear as senders in the training. All transfers of one fraud case are in one part. The parts add up to less than the total, because the transfers of held-back accounts in the training period are not used. With randomly mixed labels, no model is better than chance, so no number gives the answer away.

## Comparison on the test data

The limit for a review was chosen on the validation data. PR-AUC is 1 for a perfect order and about 0.011 for chance.

| Model | PR-AUC (95%) | ROC-AUC | Precision | Recall | F1 | False positives |
|---|---|---|---|---|---|---|
| Rules only | 0.457 (0.401 to 0.512) | 0.755 | 0.610 | 0.512 | 0.557 | 0.36% |
| Logistic regression | 0.769 (0.731 to 0.804) | 0.979 | 0.347 | 0.841 | 0.491 | 1.76% |
| Decision tree | 0.864 (0.839 to 0.885) | 0.983 | 0.432 | 0.924 | 0.588 | 1.35% |
| Random forest | 0.929 (0.911 to 0.943) | 0.998 | 0.397 | 0.972 | 0.564 | 1.64% |
| **Gradient boosting** | **0.948 (0.934 to 0.958)** | 0.999 | 0.410 | 0.986 | 0.579 | 1.58% |
| Neural network, by hand | 0.941 (0.925 to 0.952) | 0.999 | 0.411 | 0.981 | 0.580 | 1.56% |

Gradient boosting won on the validation data (0.943 against 0.931 for the network), and that decided. On the test data the intervals of these two overlap, so their order is not certain.

Precision of 0.41 means: of ten stopped transfers, about four are fraudulent and six are honest. A person looks at them.

## The chosen model

| | Fraudulent, stopped | Fraudulent, missed | Honest, stopped | Honest, passed |
|---|---|---|---|---|
| Review, score from 0.0109 | 1,809 | 25 | 2,605 | 162,432 |
| Refuse without a person, from 0.7103 | 1,451 | 383 | 64 | 164,973 |
| Review by the model or by a rule | 1,809 | 25 | 3,044 | 161,993 |

| Kind of fraud | Transfers | Found by the model | By the rules | Cases with at least one find |
|---|---|---|---|---|
| Account takeover | 306 | 96.7% | 20.6% | 98.9% |
| Dormant account emptied | 157 | 93.0% | 7.0% | 93.5% |
| Money passed through | 264 | 99.2% | 86.0% | 100% |
| Repeated failures | 663 | 99.8% | 91.7% | 100% |
| Many small tests | 444 | 99.8% | 6.8% | 100% |

- **New accounts:** PR-AUC 0.926 (0.895 to 0.955) for senders that the training did not know, 0.954 (0.945 to 0.960) for the others.
- **Probabilities:** Brier score 0.0020. A score near 0.98 was fraud in 98.8% of 1,272 cases. Between 0.1 and 0.8 there are few cases, and the scores are up to 0.16 away from the truth.
- **Speed:** 0.13 ms median and 0.16 ms p95 for a score with its reasons. The limit is 20 ms.
- **Reasons:** the three numbers shown to analysts contain the strongest one of the exact SHAP values in 85.9% of cases. In 49.9% it is also the first. They help to look in the right place, and are not an exact account of the model.

## Gate

| Condition | Result |
|---|---|
| Better than the rules: the interval of the difference is above zero | Yes, 0.442 to 0.537 |
| At most 2% false positives | Yes, 1.58% |
| p95 below 20 ms | Yes |
| The served file gives the scores of the training | Yes, largest difference 0.000003 |
| Better than earlier models | There is none |

**An honest note about the test data.** It was evaluated twice. The first run used a gate that wrongly allowed 2.2%, against the 2% of the design. Gate and review limit were corrected before its result was read. No model, setting or number was changed after it.

## The neural network by hand

Forward propagation, loss, backpropagation, SGD and Adam are written out in [network.py](../../ml/risk_model/network.py).

- Largest relative difference to numerical gradients: 2.1e-10 (limit 1e-6, AC-13). A wrong factor of 1.001 in one layer is noticed.
- PyTorch gives the same outputs and gradients with the same weights.
- It learns 50 samples by heart, with SGD and with Adam.
- Training stopped after 33 rounds. The loss fell from 0.174 to 0.046, and the quality on the validation data rose from 0.863 to 0.931.
- `python ml/worked_example.py` prints one step with every value in between.

## Limits

- Decisions of analysts exist only for stopped transfers. Trained on them alone, a later model would not learn from what was missed.
- The running system has young accounts with little history, unlike the 180 days here. Look at the trial and at the drift index before activating the model.
