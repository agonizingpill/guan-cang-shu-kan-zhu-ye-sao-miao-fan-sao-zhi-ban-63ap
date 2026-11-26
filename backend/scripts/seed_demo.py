import json
from sqlalchemy import func, select

from core.db import transaction
from domain.demo import FIXTURES
from domain.sample_registry_model import volume_samples
from domain.volumes_model import volumes

def seed():
    sizes = {}
    with transaction() as conn:
        for table, rows in FIXTURES:
            for row in rows:
                present = conn.scalar(select(table.c.code).where(table.c.code == row['code']))
                if present is None:
                    conn.execute(table.insert().values(**row))
            sizes[table.name] = conn.scalar(select(func.count()).select_from(table))
        # 闭卷册默认进入在样台账，撤出由复核员在业务接口中操作
        closed = conn.execute(select(volumes.c.code).where(volumes.c.state == '闭卷')).scalars()
        for code in closed:
            exists = conn.scalar(select(volume_samples.c.code).where(volume_samples.c.volume == code))
            if exists is None:
                conn.execute(volume_samples.insert().values(code=f'VS-{code}', volume=code, state='在样'))
        sizes[volume_samples.name] = conn.scalar(select(func.count()).select_from(volume_samples))
    return sizes

if __name__ == '__main__':
    print(json.dumps(seed(), ensure_ascii=False, sort_keys=True))
