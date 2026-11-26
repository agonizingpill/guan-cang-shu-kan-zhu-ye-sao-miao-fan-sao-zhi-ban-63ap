from core.queueing import submit, result
from core.records import get, need
from domain.sample_registry_model import bad_page_models
from domain.sample_registry_service import recheck_candidate


def estimate_count(conn, user, data):
    from domain.page_operations import estimation_payload
    check, model, suspension = estimation_payload(conn, data.check_ref)
    need(suspension is None, suspension or '坏页计数暂停')
    return submit(user, {'kind': 'estimation', 'model_code': model['code'], 'check': check})


def book_slot(conn, user, data):
    from domain.page_operations import reserve
    run = result(user, data.token)
    need(run['status'] == 'ready', '计算任务未就绪，无法预约台时')
    model = get(conn, bad_page_models, run['result']['model_code'])
    # 已算完的凭证在预约前再查一次样本资格，失效即拒绝
    need(model['status'] == '已发布',
         f"模型 {model['code']} 已停用，该预测凭证不可再用于预约")
    refusal = recheck_candidate(conn, model)
    need(refusal is None, '样本资格复核未通过，拒绝预约：' + (refusal or ''))
    return reserve(conn, data, run)
