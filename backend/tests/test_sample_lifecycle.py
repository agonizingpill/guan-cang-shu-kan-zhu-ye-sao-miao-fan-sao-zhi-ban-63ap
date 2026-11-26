import json

from sqlalchemy import select

from core.db import transaction
from core.records import get, update
from core.worker import handle_estimate, handle_training, recover_interrupted
from domain.folio_checks_model import folio_checks
from domain.sample_registry_model import bad_page_models, training_jobs, volume_samples
from domain.sample_registry_service import TRAIN_QUEUE
from domain.volumes_model import volumes


def run_training(job_code, owner='reviewer@demo.test'):
    return handle_training({'owner': owner, 'queue': TRAIN_QUEUE,
                            'input': {'kind': 'training', 'job_code': job_code}})


def store_compute(token, owner, outcome, payload, fake_broker):
    fake_broker.set(f'compute:{token}',
                    json.dumps({'owner': owner, 'status': outcome['status'],
                                'input': payload,
                                **{k: v for k, v in outcome.items() if k != 'status'}},
                               default=str), ex=3600)


def add_third_volume():
    with transaction() as conn:
        conn.execute(volumes.insert().values(
            code='MS-008', title='《溪浦随刊》第8册 · 历史校核册', first=1, last=200, state='闭卷'))
        for index in range(12):
            first = 1 + index * 15
            faults = [] if index % 4 == 3 else [
                {'page': first, 'kind': '重号'}, {'page': first + 1, 'kind': '漏拍'}]
            conn.execute(folio_checks.insert().values(
                code=f'QC-M{index:02d}', volume='MS-008', first=first, last=first + 9,
                feed='cradle' if index % 2 == 0 else 'flat', gutter=2.0 + index % 5,
                faults=faults))
        conn.execute(volume_samples.insert().values(
            code='VS-MS-008', volume='MS-008', state='在样'))


def force_candidate_metrics(job_code, model_abs, constant_abs, status='候选'):
    with transaction() as conn:
        model = conn.execute(select(bad_page_models).where(
            bad_page_models.c.job_ref == job_code)).mappings().one()
        conn.execute(bad_page_models.update().where(bad_page_models.c.code == model['code']).values(
            model_count_abs_error=model_abs, constant_count_abs_error=constant_abs))
        if status != model['status']:
            conn.execute(bad_page_models.update().where(bad_page_models.c.code == model['code']).values(
                status=status, published_at=None, retired_reason=None))
        return model['code']


def test_sample_registry_seeded_and_visible(client, seeded, auth):
    auth('reviewer')
    response = client.get('/volume_samples')
    assert response.status_code == 200
    rows = {row['volume']: row for row in response.json()}
    assert set(rows) == {'MS-006', 'MS-007'}
    assert all(row['eligible'] and row['sample_state'] == '在样' for row in rows.values())
    assert rows['MS-006']['segment_count'] == 24
    assert rows['MS-007']['segment_count'] == 12


def test_reviewer_trial_rotates_whole_volumes_and_publishes(client, seeded, auth):
    auth('reviewer')
    queued = client.post('/training_jobs/start-trial', json={'code': 'TJ-001'})
    assert queued.status_code == 200 and queued.json()['status'] == 'queued'

    outcome = run_training('TJ-001')
    assert outcome['status'] == 'ready'
    with transaction() as conn:
        job = get(conn, training_jobs, 'TJ-001')
        model = get(conn, bad_page_models, 'BM-001')
    assert job['state'] == '已完成'
    assert model['status'] == '候选'
    assert model['holdout_volumes'] == 2
    assert {fold['held_volume'] for fold in model['fold_metrics']} == {'MS-006', 'MS-007'}
    assert all(set(fold) >= {'held_volume', 'model_count_abs_error',
                             'constant_count_abs_error'} for fold in model['fold_metrics'])

    if model['model_count_abs_error'] < model['constant_count_abs_error']:
        published = client.post('/bad_page_models/publish', json={'code': 'TJ-001'})
        assert published.status_code == 200
        assert published.json()['status'] == '已发布'
    else:
        blocked = client.post('/bad_page_models/publish', json={'code': 'TJ-001'})
        assert blocked.status_code == 409
        assert '常量基线' in blocked.json()['detail']


def test_baseline_gate_blocks_and_passes(client, seeded, auth):
    auth('reviewer')
    client.post('/training_jobs/start-trial', json={'code': 'TJ-G1'})
    run_training('TJ-G1')
    bad_code = force_candidate_metrics('TJ-G1', 5.0, 4.0)
    blocked = client.post('/bad_page_models/publish', json={'code': 'TJ-G1'})
    assert blocked.status_code == 409
    assert '常量基线' in blocked.json()['detail']
    with transaction() as conn:
        assert get(conn, bad_page_models, bad_code)['status'] == '候选'

    force_candidate_metrics('TJ-G1', 3.0, 4.0)
    allowed = client.post('/bad_page_models/publish', json={'code': 'TJ-G1'})
    assert allowed.status_code == 200
    assert allowed.json()['status'] == '已发布'


def test_estimate_suspended_without_qualified_model(client, seeded, auth):
    auth('operator')
    mark = client.post('/folio_checks/mark-faults', json={
        'code': 'QC-101', 'volume': 'MS-010', 'first': 101, 'last': 120,
        'feed': 'cradle', 'gutter': 6.0,
        'faults': [{'page': 103, 'kind': '漏拍'}, {'page': 116, 'kind': '漏拍'}]})
    assert mark.status_code == 200
    response = client.post('/rescan_slots/estimate-count', json={'check_ref': 'QC-101'})
    assert response.status_code == 409
    assert '坏页计数暂停' in response.json()['detail']
    assert '已发布' in response.json()['detail']


def test_estimate_booking_and_retirement_flow(client, seeded, auth, fake_broker):
    auth('reviewer')
    client.post('/training_jobs/start-trial', json={'code': 'TJ-E1'})
    run_training('TJ-E1')
    force_candidate_metrics('TJ-E1', 1.0, 9.0, status='已发布')
    with transaction() as conn:
        update(conn, bad_page_models, 'BM-E1', status='已发布')

    # 作业员为在台页段建清点单并发起估算
    auth('operator')
    mark = client.post('/folio_checks/mark-faults', json={
        'code': 'QC-101', 'volume': 'MS-010', 'first': 101, 'last': 120,
        'feed': 'cradle', 'gutter': 6.0,
        'faults': [{'page': 103, 'kind': '漏拍'}, {'page': 109, 'kind': '重号'},
                   {'page': 116, 'kind': '漏拍'}]})
    assert mark.status_code == 200, mark.text

    queued = client.post('/rescan_slots/estimate-count', json={'check_ref': 'QC-101'})
    assert queued.status_code == 200
    token = queued.json()['token']
    with transaction() as conn:
        check = get(conn, folio_checks, 'QC-101')
    outcome = handle_estimate({'owner': 'operator@demo.test',
                               'input': {'kind': 'estimation', 'model_code': 'BM-E1', 'check': check}})
    assert outcome['status'] == 'ready'
    result = outcome['result']
    assert result['model_code'] == 'BM-E1'
    assert result['planned_pages'] >= 1
    store_compute(token, 'operator@demo.test', outcome,
                  {'kind': 'estimation', 'model_code': 'BM-E1', 'check': check}, fake_broker)

    # 复核员凭有效预测预约台时
    auth('reviewer')
    booked = client.post('/rescan_slots/book-slot', json={
        'code': 'RS-101', 'token': token, 'bench': 'ST-CR', 'day': '2026-11-24',
        'begin_at': 600, 'finish_at': 665})
    assert booked.status_code == 200, booked.text
    assert booked.json()['estimate'] == result['expected_count']

    # 样本撤出后模型停用，新的估算被拒并说明暂停原因
    withdrawn = client.post('/volume_samples/withdraw',
                            json={'code': 'VS-MS-006', 'reason': '坏页标错，闭卷册撤出'})
    assert withdrawn.status_code == 200
    assert 'BM-E1' in withdrawn.json()['retired_models']
    with transaction() as conn:
        assert get(conn, bad_page_models, 'BM-E1')['status'] == '已停用'
    suspended = client.post('/rescan_slots/estimate-count', json={'check_ref': 'QC-101'})
    assert suspended.status_code == 409
    assert '坏页计数暂停' in suspended.json()['detail']

    # 已算完的旧凭证在预约时重查资格，模型停用即拒绝预约
    stale = client.post('/rescan_slots/book-slot', json={
        'code': 'RS-102', 'token': token, 'bench': 'ST-CR', 'day': '2026-11-25',
        'begin_at': 600, 'finish_at': 665})
    assert stale.status_code == 409
    assert '已停用' in stale.json()['detail']


def test_withdraw_cascades_models_and_pending_jobs(client, seeded, auth):
    add_third_volume()
    auth('reviewer')
    client.post('/training_jobs/start-trial', json={'code': 'TJ-W1'})
    outcome = run_training('TJ-W1')
    assert outcome['status'] == 'ready'
    with transaction() as conn:
        model = get(conn, bad_page_models, 'BM-W1')
        assert model['sample_volumes'] == ['MS-006', 'MS-007', 'MS-008']
        update(conn, bad_page_models, 'BM-W1', status='已发布')

    # 排队中的任务持有含 MS-006 的冻结快照
    client.post('/training_jobs/start-trial', json={'code': 'TJ-W2'})
    with transaction() as conn:
        assert get(conn, training_jobs, 'TJ-W2')['state'] == '排队中'

    response = client.post('/volume_samples/withdraw',
                           json={'code': 'VS-MS-006', 'reason': '页码标注错误'})
    assert response.status_code == 200
    body = response.json()
    assert body['retired_models'] == ['BM-W1']
    assert body['stopped_jobs'] == ['TJ-W2']

    with transaction() as conn:
        retired = get(conn, bad_page_models, 'BM-W1')
        stopped = get(conn, training_jobs, 'TJ-W2')
        sample = get(conn, volume_samples, 'VS-MS-006')
    assert retired['status'] == '已停用' and '页码标注错误' in retired['retired_reason']
    assert stopped['state'] == '已撤出'
    assert sample['state'] == '已撤出' and sample['withdrawn_by'] == 'reviewer@demo.test'

    # 撤出后的任务再处理直接拒绝，且不产生候选版
    replay = run_training('TJ-W2')
    assert replay['status'] == 'rejected'
    with transaction() as conn:
        assert conn.execute(select(bad_page_models).where(
            bad_page_models.c.job_ref == 'TJ-W2')).mappings().first() is None


def test_withdrawn_sample_blocks_publish_of_existing_candidate(client, seeded, auth):
    auth('reviewer')
    client.post('/training_jobs/start-trial', json={'code': 'TJ-R1'})
    run_training('TJ-R1')
    force_candidate_metrics('TJ-R1', 1.0, 9.0)
    with transaction() as conn:
        assert get(conn, bad_page_models, 'BM-R1')['status'] == '候选'

    # 撤出在册样本与停用曾用该册的候选版一起生效
    withdrawn = client.post('/volume_samples/withdraw',
                            json={'code': 'VS-MS-007', 'reason': '闭卷标错撤出'})
    assert withdrawn.status_code == 200
    assert 'BM-R1' in withdrawn.json()['retired_models']
    blocked = client.post('/bad_page_models/publish', json={'code': 'TJ-R1'})
    assert blocked.status_code == 409
    assert '已停用' in blocked.json()['detail']
    assert '闭卷标错撤出' in blocked.json()['detail']


def test_recheck_refuses_stale_snapshot_candidate(client, seeded, auth):
    from domain.sample_registry_service import recheck_candidate
    auth('reviewer')
    client.post('/training_jobs/start-trial', json={'code': 'TJ-R2'})
    run_training('TJ-R2')
    with transaction() as conn:
        candidate = get(conn, bad_page_models, 'BM-R2')
        # 候选版仍保持在样状态，但试训快照记录被改动，重查必须拒绝发布
        update(conn, training_jobs, 'TJ-R2', snapshot_hash='deadbeef')
        refusal = recheck_candidate(conn, candidate)
    assert refusal == '试训快照与候选版记录不一致'
    blocked = client.post('/bad_page_models/publish', json={'code': 'TJ-R2'})
    assert blocked.status_code == 409
    assert '样本资格复核未通过' in blocked.json()['detail']


def test_worker_rechecks_sample_before_estimate(client, seeded, auth):
    auth('reviewer')
    client.post('/training_jobs/start-trial', json={'code': 'TJ-V1'})
    run_training('TJ-V1')
    with transaction() as conn:
        update(conn, bad_page_models, 'BM-V1', status='已发布')
        check = get(conn, folio_checks, 'QC-H01')
        assert get(conn, bad_page_models, 'BM-V1')['status'] == '已发布'

    client.post('/volume_samples/withdraw',
                json={'code': 'VS-MS-006', 'reason': '标错'})
    outcome = handle_estimate({'owner': 'reviewer@demo.test',
                               'input': {'kind': 'estimation', 'model_code': 'BM-V1', 'check': check}})
    assert outcome['status'] == 'rejected'
    assert '坏页计数暂停' in outcome['detail']
    assert 'MS-006' in outcome['detail']


def test_interrupted_job_resumes_with_original_snapshot(client, seeded, auth, fake_broker):
    auth('reviewer')
    queued = client.post('/training_jobs/start-trial', json={'code': 'TJ-I1'})
    token = queued.json()['token']
    # 模拟任务已被 worker 取走进 processing 队列、状态置为拟合中
    raw = fake_broker.lpop('training_requests')
    fake_broker.rpush('training_requests:processing', raw)
    with transaction() as conn:
        before = get(conn, training_jobs, 'TJ-I1')
        original_history = before['snapshot']['history']
        original_hash = before['snapshot_hash']
        update(conn, training_jobs, 'TJ-I1', state='拟合中')
        # 拟合期间新增页段，恢复后不得混入原快照
        conn.execute(folio_checks.insert().values(
            code='QC-H99', volume='MS-006', first=359, last=360, feed='flat',
            gutter=9.0, faults=[{'page': 359, 'kind': '漏拍'}]))

    recover_interrupted()
    assert fake_broker.llen('training_requests') == 1
    assert fake_broker.llen('training_requests:processing') == 0
    with transaction() as conn:
        resumed = get(conn, training_jobs, 'TJ-I1')
    assert resumed['state'] == '排队中'
    assert resumed['snapshot_hash'] == original_hash
    assert len(resumed['snapshot']['history']) == len(original_history)
    assert all(row['code'] != 'QC-H99' for row in resumed['snapshot']['history'])

    # 重放队列里的原消息，任务仍按原快照完成
    outcome = run_training('TJ-I1')
    assert outcome['status'] == 'ready'
    fake_broker.set(f'compute:{token}', json.dumps(
        {'owner': 'reviewer@demo.test', 'status': 'ready'}, default=str), ex=60)
    with transaction() as conn:
        model = get(conn, bad_page_models, 'BM-I1')
    assert model['snapshot_hash'] == original_hash
    assert model['training_segments'] == len(original_history)


def test_completed_job_replay_is_idempotent(client, seeded, auth):
    auth('reviewer')
    client.post('/training_jobs/start-trial', json={'code': 'TJ-D1'})
    first = run_training('TJ-D1')
    second = run_training('TJ-D1')
    assert first['status'] == second['status'] == 'ready'
    assert first['result']['model_code'] == second['result']['model_code'] == 'BM-D1'
    with transaction() as conn:
        rows = conn.execute(select(bad_page_models).where(
            bad_page_models.c.job_ref == 'TJ-D1')).mappings().all()
    assert len(rows) == 1


def test_trial_requires_enough_sample_volumes(client, seeded, auth):
    auth('reviewer')
    client.post('/volume_samples/withdraw',
                json={'code': 'VS-MS-007', 'reason': '只剩一册'})
    response = client.post('/training_jobs/start-trial', json={'code': 'TJ-X1'})
    assert response.status_code == 409
    assert '轮流留册' in response.json()['detail']


def test_roles_are_enforced(client, seeded, auth):
    auth('operator')
    assert client.post('/training_jobs/start-trial', json={'code': 'TJ-P1'}).status_code == 403
    assert client.post('/bad_page_models/publish', json={'code': 'TJ-P1'}).status_code == 403
    assert client.post('/volume_samples/withdraw',
                       json={'code': 'VS-MS-006', 'reason': 'x'}).status_code == 403
    # 作业员仍可发起估算（在无合格模型时收到业务暂停说明而非权限错误）
    client.post('/folio_checks/mark-faults', json={
        'code': 'QC-101', 'volume': 'MS-010', 'first': 101, 'last': 120,
        'feed': 'cradle', 'gutter': 6.0,
        'faults': [{'page': 103, 'kind': '漏拍'}]})
    assert client.post('/rescan_slots/estimate-count',
                       json={'check_ref': 'QC-101'}).status_code == 409

    auth('viewer')
    assert client.post('/training_jobs/start-trial', json={'code': 'TJ-P2'}).status_code == 403
    assert client.get('/bad_page_models').status_code == 200
