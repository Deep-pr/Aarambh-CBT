from django.urls import path
from django.views.generic import RedirectView
from . import views

app_name = 'students'

urlpatterns = [
    path('', RedirectView.as_view(pattern_name='students:dashboard', permanent=False)),
    path('dashboard/', views.dashboard_view, name='dashboard'),
    path('history/', views.exam_history_view, name='history'),
    path('scoreboard/', views.scoreboard_view, name='scoreboard'),
    path('revision/', views.revision_hub_view, name='revision_hub'),
    path('bookmarks/toggle/', views.api_toggle_bookmark, name='api_toggle_bookmark'),
    path('results/<uuid:attempt_id>/', views.student_result_detail_view, name='result_detail'),
    path('results/<uuid:attempt_id>/explain-mistake/', views.api_explain_mistake, name='api_explain_mistake'),
    path('profile/', views.student_profile_view, name='profile'),
    path('profile/photo/', views.api_student_avatar_upload, name='api_photo_upload'),
]
