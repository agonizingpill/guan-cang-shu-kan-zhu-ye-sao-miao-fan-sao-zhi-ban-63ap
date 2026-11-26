import json
from pathlib import Path
from traceback import print_exc

from sqlalchemy import select

from core.db import transaction
from core.queueing import QUEUE, broker
from domain.learning import estimate_with_model, stable_hash, train_candidate
from domain.sample_registry_model import bad_page_models, training_jobs
from domain.sample_registry_service import TRAIN_QUEUE, recheck_candidate

pulse = Path('/tmp/compute-heartbeat')
QUEUES = (QUEUE, TRAIN_QUEUE)


def _processing(queue):
    return f'{queue}:processing'


def recover_interrupted():
    """拟合中断后恢复：任务仍用创建时冻结的原快照，排队重放即可。"""
    with transaction() as conn:
        stuck = conn.execute(select(training_jobs).where(
            training_jobs.c.state == '拟合中')).mappings()
        for job in stuck:
            conn.execute(training_jobs.update().where(training_jobs.c.code == job['code']).values(
                state='排队中', detail='拟合中断恢复，沿用原样本快照重新排队'))
    for queue in QUEUES:
        for raw in broker.lrange(_processing(queue), 0, -1):
            with broker.pipeline() as pipe:
                pipe.lpush(queue, raw)
                pipe.lrem(_processing(queue), 1, raw)
                pipe.execute()


def handle_training(job):
    job_code = job['input']['job_code']
    with transaction() as conn:
        row = conn.execute(select(training_jobs).where(
            training_jobs.c.code == job_code).with_for_update()).mappings().first()
        if row is None:
            return {'status': 'rejected', 'detail': f'试训任务 {job_code} 不存在'}
        task = dict(row)
        if task['state'] == '已撤出':
            return {'status': 'rejected', 'detail': '样本册已撤出，任务按原快照停止，不再拟合'}
        if task['state'] == '已完成':
            existing = conn.execute(select(bad_page_models).where(
                bad_page_models.c.job_ref == job_code)).mappings().first()
            if existing is not None:
                return {'status': 'ready', 'result': {'job_code': job_code,
                                                       'model_code': dict(existing)['code']}}
            # 任务已完成但候选版缺失（事务中断），用原快照重新拟合
        conn.execute(training_jobs.update().where(training_jobs.c.code == job_code).values(
            state='拟合中', detail=None))
        snapshot = task['snapshot']
    # 拟合在事务外执行，避免长事务锁住样本台账
    candidate = train_candidate(snapshot)
    with transaction() as conn:
        row = conn.execute(select(training_jobs).where(
            training_jobs.c.code == job_code).with_for_update()).mappings().first()
        task = dict(row)
        if task['state'] == '已撤出':
            return {'status': 'rejected', 'detail': '样本册已撤出，候选版不予登记'}
        candidate['snapshot_hash'] = task['snapshot_hash']
        model_code = f"BM-{job_code.removeprefix('TJ-')}"
        candidate['code'] = model_code
        candidate['job_ref'] = job_code
        candidate['status'] = '候选'
        candidate['input_hash'] = stable_hash(snapshot)
        columns = {key: value for key, value in candidate.items() if key in (
            'code', 'job_ref', 'status', 'intercept', 'coef_cradle', 'coef_gutter', 'alpha',
            'max_iter', 'training_segments', 'holdout_volumes', 'model_count_abs_error',
            'constant_count_abs_error', 'model_poisson_deviance', 'constant_poisson_deviance',
            'fold_metrics', 'sample_volumes', 'snapshot_hash', 'input_hash')}
        conn.execute(bad_page_models.insert().values(**columns))
        conn.execute(training_jobs.update().where(training_jobs.c.code == job_code).values(
            state='已完成', detail=None))
    return {'status': 'ready', 'result': {'job_code': job_code, 'model_code': model_code,
            'model_count_abs_error': candidate['model_count_abs_error'],
            'constant_count_abs_error': candidate['constant_count_abs_error']}}


def handle_estimate(job):
    payload = job['input']
    with transaction() as conn:
        model = conn.execute(select(bad_page_models).where(
            bad_page_models.c.code == payload['model_code']).with_for_update()).mappings().first()
        if model is None:
            return {'status': 'rejected', 'detail': f"模型 {payload['model_code']} 不存在"}
        model = dict(model)
        if model['status'] != '已发布':
            return {'status': 'rejected',
                    'detail': f"模型 {model['code']} 已停用（{model['retired_reason'] or '状态非已发布'}），坏页计数暂停"}
        refusal = recheck_candidate(conn, model)
        if refusal is not None:
            return {'status': 'rejected', 'detail': '样本资格失效，坏页计数暂停：' + refusal}
        check = payload['check']
        result = estimate_with_model(model, check)
    return {'status': 'ready', 'result': result}


def serve():
    while True:
        broker.ping()
        pulse.touch()
        moved = None
        for queue in QUEUES:
            moved = broker.blmove(queue, _processing(queue), timeout=2, src='LEFT', dest='RIGHT')
            if moved is not None:
                current_queue = queue
                break
        if moved is None:
            continue
        item = json.loads(moved)
        status = {'owner': item['owner'], 'input': item['input']}
        try:
            if item.get('queue') == TRAIN_QUEUE or current_queue == TRAIN_QUEUE:
                outcome = handle_training(item)
            else:
                outcome = handle_estimate(item)
            status.update(outcome)
        except ValueError as exc:
            status.update(status='rejected', detail=str(exc))
        except Exception:
            print_exc()
            status.update(status='rejected', detail='计算失败，请检查输入和 worker 日志')
        with broker.pipeline() as pipe:
            pipe.set(f'compute:{item["token"]}', json.dumps(status, allow_nan=False), ex=86400)
            pipe.lrem(_processing(current_queue), 1, moved)
            pipe.execute()
        pulse.touch()

if __name__ == '__main__':
    recover_interrupted()
    serve()
