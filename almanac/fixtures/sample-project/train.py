import numpy as np
import pandas as pd
import xgboost as xgb


def score(preds, dtrain):
    # metric must return (name, value)
    return 'mae', float(np.abs(preds - dtrain.get_label()).mean())


def build():
    arr = np.zeros(3, dtype=np.float)          # np.float: removed in numpy 1.24
    df = pd.DataFrame({'a': [1]})
    df = df.append({'a': 2}, ignore_index=True)  # DataFrame.append: removed in pandas 2.0
    for name, col in df.iteritems():             # iteritems: removed in pandas 2.0
        _ = (name, col)
    return arr, df


def train(param, dtrain):
    return xgb.cv(param, dtrain, num_boost_round=10, nfold=5, feval=score)  # feval -> custom_metric
