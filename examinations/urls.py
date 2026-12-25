from django.urls import path
from . import views

app_name = 'examinations'

urlpatterns = [
    path('<int:exam_id>/instructions/', views.exam_instructions_view, name='instructions'),
    path('<int:exam_id>/start/', views.exam_start_view, name='start'),
    path('attempt/<uuid:attempt_id>/', views.exam_interface_view, name='interface'),
    path('attempt/<uuid:attempt_id>/save/', views.api_save_answer, name='api_save'),
    path('attempt/<uuid:attempt_id>/timer/', views.api_timer_sync, name='api_timer'),
    path('attempt/<uuid:attempt_id>/proctor/', views.api_proctor_event, name='api_proctor'),
    path('attempt/<uuid:attempt_id>/submit/', views.exam_submit_view, name='submit'),
    path('receipt/<uuid:attempt_id>/', views.exam_receipt_view, name='receipt'),
]
