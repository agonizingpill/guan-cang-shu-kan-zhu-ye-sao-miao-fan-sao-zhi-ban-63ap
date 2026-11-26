from fastapi import APIRouter, Depends

from core.audit import record
from core.auth import actor, allow
from core.db import transaction
from domain import sample_registry_service as service
from domain.sample_registry_schemas import PublishCandidate, StartTrial, WithdrawSample

router = APIRouter()


@router.get('/volume_samples')
def list_volume_samples(user=Depends(actor)):
    with transaction() as conn:
        return service.sample_volumes(conn)


@router.get('/training_jobs')
def list_training_jobs(user=Depends(actor)):
    with transaction() as conn:
        return service.list_jobs(conn)


@router.get('/bad_page_models')
def list_bad_page_models(user=Depends(actor)):
    with transaction() as conn:
        return service.list_models(conn)


@router.post('/training_jobs/start-trial')
def start_trial(data: StartTrial, user=Depends(actor)):
    allow(user, ('reviewer',))
    with transaction() as conn:
        output = service.start_trial(conn, user, data)
        record(conn, user, 'training_jobs.start_trial')
        return output


@router.post('/bad_page_models/publish')
def publish_candidate(data: PublishCandidate, user=Depends(actor)):
    allow(user, ('reviewer',))
    with transaction() as conn:
        output = service.publish_candidate(conn, user, data)
        record(conn, user, 'bad_page_models.publish')
        return output


@router.post('/volume_samples/withdraw')
def withdraw_sample(data: WithdrawSample, user=Depends(actor)):
    allow(user, ('reviewer',))
    with transaction() as conn:
        output = service.withdraw_sample(conn, user, data)
        record(conn, user, 'volume_samples.withdraw')
        return output
