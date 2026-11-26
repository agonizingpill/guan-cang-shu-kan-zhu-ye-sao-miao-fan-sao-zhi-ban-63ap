import numpy as np

from domain.learning import (ALPHA, MAX_ITER, estimate_with_model, exposure, features,
                             train_candidate, _fit, _restore_rate)


def _rows(volume, seed):
    rng = np.random.default_rng(seed)
    rows = []
    for index in range(14):
        feed = 'cradle' if index % 2 == 0 else 'flat'
        gutter = float(2 + (index % 6))
        rate = np.exp(-2.2 + 0.35 * int(feed == 'cradle') + 0.08 * gutter)
        count = int(rng.poisson(rate * 10))
        first = index * 12 + 1
        faults = [{'page': first + k, 'kind': '漏拍'} for k in range(count)]
        rows.append({'code': f'{volume}-{index:02d}', 'volume': volume, 'first': first,
                     'last': first + 9, 'feed': feed, 'gutter': gutter, 'faults': faults})
    return rows


def test_train_candidate_rotates_each_whole_volume_and_beats_baseline():
    snapshot = {'history': _rows('VA', 1) + _rows('VB', 2), 'sample_volumes': ['VA', 'VB']}
    candidate = train_candidate(snapshot)
    assert candidate['holdout_volumes'] == 2
    assert {fold['held_volume'] for fold in candidate['fold_metrics']} == {'VA', 'VB'}
    for fold in candidate['fold_metrics']:
        assert fold['holdout_segments'] == 14
        assert fold['model_count_abs_error'] >= 0
        assert fold['constant_count_abs_error'] >= 0
    assert candidate['training_segments'] == 28
    assert candidate['sample_volumes'] == ['VA', 'VB']
    assert candidate['alpha'] == ALPHA and candidate['max_iter'] == MAX_ITER
    # 生成过程含可建模特征，留出整册检验下候选版偏差应低于同批常量基线
    assert candidate['model_count_abs_error'] < candidate['constant_count_abs_error']


def test_stored_coefficients_reproduce_live_predictions():
    snapshot = {'history': _rows('VA', 3) + _rows('VB', 4), 'sample_volumes': ['VA', 'VB']}
    candidate = train_candidate(snapshot)
    candidate['code'] = 'BM-UNIT'
    check = {'code': 'QC-900', 'volume': 'VC', 'first': 5, 'last': 16,
             'feed': 'cradle', 'gutter': 5.0, 'faults': []}
    live = _fit(snapshot['history'])
    live_rate = float(live.predict([features(check)])[0])
    stored_rate = float(_restore_rate(candidate, [check])[0])
    assert np.isclose(stored_rate, live_rate, rtol=1e-10)

    estimate = estimate_with_model(candidate, check)
    assert estimate['model_code'] == 'BM-UNIT'
    assert estimate['exposure_pages'] == exposure(check)
    assert np.isclose(estimate['expected_count'],
                      round(live_rate * exposure(check), 4), rtol=1e-9)
    assert estimate['planned_pages'] == int(np.ceil(live_rate * exposure(check)))
    assert estimate['holdout_volumes'] == 2
