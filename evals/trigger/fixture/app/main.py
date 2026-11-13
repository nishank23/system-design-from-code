from fastapi import FastAPI
from celery import Celery

app = FastAPI()
celery = Celery(broker='redis://redis:6379/0')
