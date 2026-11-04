"""predict_signal must only report what a real model produced.

It used to answer "Bullish, 85.32%" when the model file was missing, and always
listed the same chart patterns even though no pattern detection runs there.
"""

import json
from unittest import mock

import numpy as np
import pandas as pd
from django.test import RequestFactory

from marketdata import views


def _call(symbol="NIFTY"):
    request = RequestFactory().get(f"/marketdata/api/predict/{symbol}/")
    return views.predict_signal(request, symbol)


def _history():
    close = 100 + np.cumsum(np.sin(np.arange(60)))
    return pd.DataFrame({"Close": close})


def test_missing_model_returns_error_without_a_prediction(tmp_path):
    with mock.patch.object(views, "MODEL_FILE", str(tmp_path / "absent.pkl")), \
            mock.patch.object(views.yf, "Ticker") as ticker:
        response = _call()

    body = json.loads(response.content)
    assert response.status_code == 503
    assert set(body) == {"error"}
    ticker.assert_not_called()


def test_real_model_result_is_reported_without_invented_patterns(tmp_path):
    model_file = tmp_path / "model.pkl"
    model_file.write_bytes(b"placeholder")
    model = mock.Mock()
    model.predict.return_value = [0]
    model.predict_proba.return_value = np.array([[0.61, 0.39]])

    with mock.patch.object(views, "MODEL_FILE", str(model_file)), \
            mock.patch.object(views.joblib, "load", return_value=model), \
            mock.patch.object(views.yf, "Ticker") as ticker:
        ticker.return_value.history.return_value = _history()
        response = _call()

    body = json.loads(response.content)
    assert response.status_code == 200
    assert body["trend"].startswith("Bearish")
    assert body["confidence"] == "61.00%"
    assert body["patterns"] == []
