from datetime import datetime, timezone

from sqlalchemy import func, select

from core.queueing import submit
from core.records import get, insert, need, scan, update
from domain.folio_checks_model import folio_checks
from domain.learning import stable_hash
from domain.sample_registry_model import bad_page_models, training_jobs, volume_samples
from domain.volumes_model import volumes

TRAIN_QUEUE = 'training_requests'
MIN_SAMPLE_VOLUMES = 2
MIN_SAMPLE_SEGMENTS = 12


def _now():
    return datetime.now(timezone.utc)


def eligible_sample_rows(conn):
    """闭卷且样本台账仍在样的册，其全部页段才是合格样本。"""
    query = (
        select(folio_checks)
        .join(volumes, folio_checks.c.volume == volumes.c.code)
        .join(volume_samples, volume_samples.c.volume == volumes.c.code)
        .where(volumes.c.state == '闭卷', volume_samples.c.state == '在样')
        .order_by(folio_checks.c.volume, folio_checks.c.first)
    )
    return [dict(row) for row in conn.execute(query).mappings()]


def sample_volumes(conn):
    query = (
        select(volumes.c.code.label('volume'), volumes.c.title,
               volume_samples.c.code.label('sample_code'),
               volume_samples.c.state.label('sample_state'),
               volume_samples.c.withdrawn_reason, volume_samples.c.withdrawn_by,
               volume_samples.c.withdrawn_at,
               func.count(folio_checks.c.code).label('segment_count'))
        .outerjoin(volume_samples, volume_samples.c.volume == volumes.c.code)
        .outerjoin(folio_checks, folio_checks.c.volume == volumes.c.code)
        .where(volumes.c.state == '闭卷')
        .group_by(volumes.c.code, volume_samples.c.code)
        .order_by(volumes.c.code)
    )
    result = []
    for row in conn.execute(query).mappings():
        item = dict(row)
        item['eligible'] = item['sample_state'] == '在样'
        result.append(item)
    return result


def ensure_sample_registry(conn):
    """为新闭卷册补建在样台账（演示初始化与新增闭卷册共用）。"""
    query = select(volumes.c.code).outerjoin(
        volume_samples, volume_samples.c.volume == volumes.c.code).where(
        volumes.c.state == '闭卷', volume_samples.c.code.is_(None))
    for code in conn.execute(query).scalars():
        conn.execute(volume_samples.insert().values(
            code=f'VS-{code}', volume=code, state='在样'))


def build_snapshot(conn):
    ensure_sample_registry(conn)
    rows = eligible_sample_rows(conn)
    volumes_in_sample = sorted({row['volume'] for row in rows})
    need(len(volumes_in_sample) >= MIN_SAMPLE_VOLUMES,
         f'合格样本仅覆盖 {len(volumes_in_sample)} 册闭卷册，轮流留册检验至少需要 {MIN_SAMPLE_VOLUMES} 册在样')
    need(len(rows) >= MIN_SAMPLE_SEGMENTS,
         f'合格样本仅 {len(rows)} 个页段，试训至少需要 {MIN_SAMPLE_SEGMENTS} 个在样页段')
    need(sum(len(row['faults']) for row in rows) > 0, '在样页段没有任何坏页记录，无法拟合坏页计数')
    return {'history': rows, 'sample_volumes': volumes_in_sample}


def start_trial(conn, user, data):
    need(data.code.startswith('TJ-'), '试训任务号须以 TJ- 开头')
    snapshot = build_snapshot(conn)
    snapshot_hash = stable_hash(snapshot)
    insert(conn, training_jobs, code=data.code, requested_by=user['sub'], state='排队中',
           snapshot=snapshot, snapshot_hash=snapshot_hash, detail=None, created_at=_now())
    return submit(user, {'kind': 'training', 'job_code': data.code}, queue=TRAIN_QUEUE)


def publish_candidate(conn, user, data):
    job = get(conn, training_jobs, data.code, lock=True)
    need(job['state'] == '已完成', '只有拟合完成的试训任务可发布候选版')
    candidate = conn.execute(
        select(bad_page_models).where(bad_page_models.c.job_ref == job['code']).with_for_update()
    ).mappings().first()
    need(candidate is not None, '该试训任务没有候选版，无法发布')
    candidate = dict(candidate)
    need(candidate['status'] == '候选',
         f"候选版已{candidate['status']}，不能发布；停用原因：{candidate['retired_reason'] or '无'}")
    refusal = recheck_candidate(conn, candidate)
    need(refusal is None, '样本资格复核未通过，拒绝发布：' + (refusal or ''))
    need(candidate['model_count_abs_error'] < candidate['constant_count_abs_error'],
         f"候选版坏页计数偏差 {candidate['model_count_abs_error']} 未低于同批常量基线 "
         f"{candidate['constant_count_abs_error']}，拒绝发布")
    update(conn, bad_page_models, candidate['code'], status='已发布', published_at=_now(),
           retired_reason=None)
    return get(conn, bad_page_models, candidate['code'])


def recheck_candidate(conn, candidate):
    """已算完的候选版发布/取用前重查样本资格，任一在册样本失效即拒绝。"""
    active = {row['volume'] for row in eligible_sample_rows(conn)}
    used = set(candidate['sample_volumes'])
    missing = sorted(used - active)
    if missing:
        return '以下闭卷册已撤出样本或不再闭卷：' + '、'.join(missing)
    snapshot_hash = conn.execute(
        select(training_jobs.c.snapshot_hash).where(training_jobs.c.code == candidate['job_ref'])
    ).scalar()
    if snapshot_hash != candidate['snapshot_hash']:
        return '试训快照与候选版记录不一致'
    return None


def active_published_model(conn):
    row = conn.execute(
        select(bad_page_models).where(bad_page_models.c.status == '已发布')
        .order_by(bad_page_models.c.published_at.desc(), bad_page_models.c.code.desc()).limit(1)
    ).mappings().first()
    return dict(row) if row is not None else None


def withdraw_sample(conn, user, data):
    ensure_sample_registry(conn)
    sample = get(conn, volume_samples, data.code, lock=True)
    need(sample['state'] == '在样', '该闭卷册样本已撤出，无需重复操作')
    volume_code = sample['volume']
    update(conn, volume_samples, sample['code'], state='已撤出',
           withdrawn_reason=data.reason, withdrawn_by=user['sub'], withdrawn_at=_now())
    # 撤样与停用曾拿该册训练或验证的模型一起生效
    retired = []
    for model in scan(conn, bad_page_models):
        if model['status'] != '已停用' and volume_code in (model['sample_volumes'] or []):
            update(conn, bad_page_models, model['code'], status='已停用',
                   retired_reason=f'样本册 {volume_code} 撤出：{data.reason}')
            retired.append(model['code'])
    # 排队/拟合中的任务沿用原快照，但样本撤出后任务一并标记，恢复重放仍读原快照
    pending = conn.execute(select(training_jobs).where(
        training_jobs.c.state.in_(('排队中', '拟合中'))).with_for_update()).mappings()
    stopped_jobs = []
    for job in pending:
        used_volumes = {row['volume'] for row in job['snapshot']['history']}
        if volume_code in used_volumes:
            update(conn, training_jobs, job['code'], state='已撤出',
                   detail=f'样本册 {volume_code} 撤出，任务停止；快照保持冻结')
            stopped_jobs.append(job['code'])
    return {'code': sample['code'], 'volume': volume_code, 'state': '已撤出',
            'retired_models': retired, 'stopped_jobs': stopped_jobs}


def list_jobs(conn):
    return [dict(row) for row in conn.execute(
        select(training_jobs).order_by(training_jobs.c.created_at.desc(), training_jobs.c.code.desc())
    ).mappings()]


def list_models(conn):
    return scan(conn, bad_page_models)
