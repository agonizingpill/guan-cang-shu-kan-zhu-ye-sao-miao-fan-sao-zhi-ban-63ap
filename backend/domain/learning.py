from hashlib import sha256
from math import ceil
import json

import numpy as np
from sklearn.linear_model import PoissonRegressor
from sklearn.metrics import mean_poisson_deviance

ALPHA = .015
MAX_ITER = 200


def features(row):
    return [int(row['feed'] == 'cradle'), row['gutter']]


def exposure(row):
    return row['last'] - row['first'] + 1


def fault_count(row):
    return len(row['faults'])


def stable_hash(payload):
    return sha256(json.dumps(payload, sort_keys=True, ensure_ascii=False, default=str).encode()).hexdigest()


def _fit(rows):
    weights = np.asarray([exposure(row) for row in rows], dtype=float)
    counts = np.asarray([fault_count(row) for row in rows], dtype=float)
    regressor = PoissonRegressor(alpha=ALPHA, max_iter=MAX_ITER)
    regressor.fit([features(row) for row in rows], counts / weights, sample_weight=weights)
    return regressor


def _rate_predict(regressor, rows):
    return np.asarray(regressor.predict([features(row) for row in rows]), dtype=float)


def train_candidate(snapshot):
    """轮流留出一整册做检验，逐折比较候选版与同批常量基线的坏页计数偏差。"""
    rows = snapshot['history']
    volumes = sorted({row['volume'] for row in rows})
    folds = []
    model_abs = constant_abs = 0.0
    model_dev_num = constant_dev_num = 0.0
    dev_weight = 0
    for held_volume in volumes:
        train = [row for row in rows if row['volume'] != held_volume]
        holdout = [row for row in rows if row['volume'] == held_volume]
        weights = np.asarray([exposure(row) for row in train], dtype=float)
        counts = np.asarray([fault_count(row) for row in train], dtype=float)
        constant_rate = counts.sum() / weights.sum()
        regressor = _fit(train)
        holdout_exposures = np.asarray([exposure(row) for row in holdout], dtype=float)
        holdout_counts = np.asarray([fault_count(row) for row in holdout], dtype=float)
        model_pred = _rate_predict(regressor, holdout) * holdout_exposures
        constant_pred = np.full_like(holdout_exposures, constant_rate) * holdout_exposures
        fold_model_abs = float(np.abs(model_pred - holdout_counts).sum())
        fold_constant_abs = float(np.abs(constant_pred - holdout_counts).sum())
        model_abs += fold_model_abs
        constant_abs += fold_constant_abs
        model_dev = float(mean_poisson_deviance(holdout_counts, model_pred))
        constant_dev = float(mean_poisson_deviance(holdout_counts, constant_pred))
        folds.append({'held_volume': held_volume, 'holdout_segments': len(holdout),
                      'model_count_abs_error': round(fold_model_abs, 5),
                      'constant_count_abs_error': round(fold_constant_abs, 5),
                      'model_poisson_deviance': round(model_dev, 5),
                      'constant_poisson_deviance': round(constant_dev, 5)})
        model_dev_num += model_dev * len(holdout)
        constant_dev_num += constant_dev * len(holdout)
        dev_weight += len(holdout)
    final = _fit(rows)
    return {
        'algorithm': 'PoissonRegressor',
        'intercept': float(final.intercept_),
        'coef_cradle': float(final.coef_[0]),
        'coef_gutter': float(final.coef_[1]),
        'alpha': ALPHA,
        'max_iter': MAX_ITER,
        'training_segments': len(rows),
        'holdout_volumes': len(volumes),
        'model_count_abs_error': round(float(model_abs), 5),
        'constant_count_abs_error': round(float(constant_abs), 5),
        'model_poisson_deviance': round(model_dev_num / dev_weight, 5),
        'constant_poisson_deviance': round(constant_dev_num / dev_weight, 5),
        'fold_metrics': folds,
        'sample_volumes': volumes,
        'snapshot_hash': stable_hash(snapshot),
    }


def _restore_rate(candidate, rows):
    """按已发布系数直接还原泊松速率，避免依赖拟合器内部状态。"""
    intercept = float(candidate['intercept'])
    coef = np.asarray([float(candidate['coef_cradle']), float(candidate['coef_gutter'])])
    design = np.asarray([features(row) for row in rows], dtype=float)
    return np.exp(design @ coef + intercept)


def estimate_with_model(candidate, check):
    """用已发布模型估计页段坏页数；没有合格模型时由调用方说明暂停原因。"""
    rate = float(_restore_rate(candidate, [check])[0])
    forecast = rate * exposure(check)
    return {'algorithm': 'PoissonRegressor',
            'model_code': candidate['code'],
            'expected_count': round(forecast, 4),
            'planned_pages': ceil(forecast),
            'exposure_pages': exposure(check),
            'training_segments': candidate['training_segments'],
            'holdout_volumes': candidate['holdout_volumes'],
            'model_count_abs_error': candidate['model_count_abs_error'],
            'constant_count_abs_error': candidate['constant_count_abs_error'],
            'input_hash': stable_hash({'check': check, 'model': candidate['code'],
                                       'snapshot_hash': candidate['snapshot_hash']})}
