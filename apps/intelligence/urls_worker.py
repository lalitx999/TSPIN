from django.urls import path

from . import views_worker

app_name = 'ai_worker'

urlpatterns = [
    path('claim/', views_worker.claim_view, name='claim'),
    path('jobs/<uuid:job_id>/result/', views_worker.result_view, name='result'),
]
