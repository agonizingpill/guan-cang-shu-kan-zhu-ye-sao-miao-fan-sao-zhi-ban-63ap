from sqlalchemy import (CheckConstraint, Column, DateTime, Float, ForeignKey,
                        Integer, JSON, String, Table)

from core.db import metadata


# 闭卷册的样本资格台账。闭卷册的页段是坏页模型的唯一合法样本来源，
# 复核员可将标错的闭卷册撤出样本；撤出会级联停用所有用过该册的模型。
volume_samples = Table('volume_samples', metadata,
    Column('code', String(64), primary_key=True),
    Column('volume', String(64), ForeignKey('volumes.code'), nullable=False, unique=True),
    Column('state', String(160), nullable=False),
    Column('withdrawn_reason', String(400), nullable=True),
    Column('withdrawn_by', String(160), nullable=True),
    Column('withdrawn_at', DateTime, nullable=True),
    CheckConstraint("state in ('在样','已撤出')"),
)

# 复核员发起的坏页模型试训任务。任务创建时冻结样本快照，
# 拟合中断后重放仍读取同一份快照，不重新采样。
training_jobs = Table('training_jobs', metadata,
    Column('code', String(64), primary_key=True),
    Column('requested_by', String(160), nullable=False),
    Column('state', String(160), nullable=False),
    Column('snapshot', JSON, nullable=False),
    Column('snapshot_hash', String(64), nullable=False),
    Column('detail', String(400), nullable=True),
    Column('created_at', DateTime, nullable=False),
    CheckConstraint("state in ('排队中','拟合中','已完成','被拒绝','已撤出')"),
)

# 候选版与已发布坏页模型。轮流留出整册做检验，坏页计数偏差
# 低于同批常量基线才允许发布；样本失效后模型必须停用。
bad_page_models = Table('bad_page_models', metadata,
    Column('code', String(64), primary_key=True),
    Column('job_ref', String(64), ForeignKey('training_jobs.code'), nullable=False),
    Column('status', String(160), nullable=False),
    Column('intercept', Float, nullable=False),
    Column('coef_cradle', Float, nullable=False),
    Column('coef_gutter', Float, nullable=False),
    Column('alpha', Float, nullable=False),
    Column('max_iter', Integer, nullable=False),
    Column('training_segments', Integer, nullable=False),
    Column('holdout_volumes', Integer, nullable=False),
    Column('model_count_abs_error', Float, nullable=False),
    Column('constant_count_abs_error', Float, nullable=False),
    Column('model_poisson_deviance', Float, nullable=False),
    Column('constant_poisson_deviance', Float, nullable=False),
    Column('fold_metrics', JSON, nullable=False),
    Column('sample_volumes', JSON, nullable=False),
    Column('snapshot_hash', String(64), nullable=False),
    Column('input_hash', String(64), nullable=False),
    Column('published_at', DateTime, nullable=True),
    Column('retired_reason', String(400), nullable=True),
    CheckConstraint("status in ('候选','已发布','已停用')"),
)
