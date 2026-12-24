# The risk model

Trains five kinds of models on invented transfers, measures them honestly, and exports the best one if it passes the gate. The design is in the [Blueprint, section 10](../docs/implementation/TECHNICAL-BLUEPRINT.md), the result in the [report](../docs/performance-reports/2026-12-25-risk-model.md).

```bash
scripts/train.sh data     # the invented transfers, always the same for one seed: about 3 minutes, 2 GB of memory
scripts/train.sh train    # about 3 minutes with 4 processors
scripts/train.sh test
```

On GitHub, a push to a branch `model/…` does the same and offers the result as the file `model`.

| Part | Content |
|---|---|
| `risk_model/data.py` | Numbers and labels from the transfers. Split by time and by account |
| `risk_model/network.py` | The neural network by hand: forward, loss, backpropagation, SGD and Adam |
| `risk_model/models.py` | The five models |
| `risk_model/evaluate.py` | Quality with confidence intervals, calibration, limits |
| `risk_model/export.py` | ONNX |
| `train.py` | All of it, the gate, and the record in MLflow |
| `worked_example.py` | One training step with every value in between |
| `../shared/risk-features` | The numbers that a model sees. The Risk Service uses the same package |

## Bring a new model into the system

1. Copy its folder from `ml/models/` to `services/risk-service/src/risk_service/models/`.
2. Run the tests and release. The service registers the model as `SHADOW`: it scores every transfer and decides nothing.
3. Compare its trial with the reviews under **Operations → Risk models**, then activate it there. The way back is in [RB-08](../docs/runbooks/RB-08-RISK-MODEL.md).

Compare trainings with `mlflow ui --backend-store-uri sqlite:///ml/models/registry.db` in the `dtps-ml:local` image.
