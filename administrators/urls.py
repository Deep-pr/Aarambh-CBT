from django.urls import path
from django.views.generic import RedirectView
from . import views

app_name = 'administrators'

urlpatterns = [
    path('', RedirectView.as_view(pattern_name='administrators:dashboard', permanent=False)),
    path('dashboard/', views.dashboard_view, name='dashboard'),
    path('profile/', views.admin_profile_view, name='profile'),
    path('profile/photo/', views.api_admin_avatar_upload, name='api_photo_upload'),
    # Students
    path('students/', views.students_list_view, name='students_list'),
    path('students/purge-unverified/', views.students_purge_unverified_view, name='students_purge_unverified'),
    path('students/<int:user_id>/', views.student_detail_view, name='student_detail'),
    path('students/<int:user_id>/toggle-active/', views.student_toggle_active_view, name='student_toggle_active'),
    path('students/<int:user_id>/verify-email/', views.student_verify_email_view, name='student_verify_email'),
    path('students/<int:user_id>/delete-unverified/', views.student_delete_unverified_view, name='student_delete_unverified'),
    # Syllabus
    path('syllabus/', views.syllabus_manage_view, name='syllabus'),
    # Question Bank
    path('questions/', views.question_bank_view, name='question_bank'),
    path('questions/create/', views.question_create_view, name='question_create'),
    path('questions/import-csv/', views.question_import_csv_view, name='question_import_csv'),
    path('questions/<int:question_id>/edit/', views.question_edit_view, name='question_edit'),
    path('questions/<int:question_id>/delete/', views.question_delete_view, name='question_delete'),
    # AI Engine
    path('ai/generate/', views.ai_generator_view, name='ai_generator'),
    path('ai/daily-schedule/', views.daily_schedule_view, name='daily_schedule'),
    path('ai/daily-schedule/<int:run_id>/publish/', views.daily_run_publish_view, name='daily_run_publish'),
    path('ai/pending-review/', views.ai_pending_review_view, name='ai_pending_review'),
    path('ai/pending-review/bulk/', views.ai_bulk_decision_view, name='ai_bulk_decision'),
    path('ai/questions/<int:question_id>/decision/', views.question_approve_reject_view, name='question_decision'),
    path('api/chapters/', views.api_chapters_for_subject, name='api_chapters'),
    path('api/topics/', views.api_topics_for_chapter, name='api_topics'),
    # Examinations
    path('exams/', views.exam_list_view, name='exam_list'),
    path('exams/create/', views.exam_create_view, name='exam_create'),
    path('exams/ai-build/', views.ai_exam_builder_view, name='ai_exam_builder'),
    path('exams/<int:exam_id>/edit/', views.exam_edit_view, name='exam_edit'),
    path('exams/<int:exam_id>/builder/', views.exam_builder_view, name='exam_builder'),
    path('exams/<int:exam_id>/toggle-publish/', views.exam_toggle_publish_view, name='exam_toggle_publish'),
    path('exams/<int:exam_id>/archive/', views.exam_archive_or_delete_view, name='exam_archive'),
    path('exams/<int:exam_id>/toggle-results/', views.exam_toggle_results_release_view, name='exam_toggle_results'),
    path('exams/<int:exam_id>/toggle-solutions/', views.exam_toggle_solutions_view, name='exam_toggle_solutions'),
    # Results, Leaderboards & Exports
    path('results/', views.results_list_view, name='results_list'),
    path('results/bulk-release/', views.results_bulk_release_view, name='results_bulk_release'),
    path('results/<int:result_id>/', views.result_detail_view, name='result_detail'),
    path('results/<int:result_id>/toggle-release/', views.result_toggle_release_view, name='result_toggle_release'),
    path('leaderboard/', views.leaderboard_view, name='leaderboard'),
    path('results/export-csv/', views.export_results_csv_view, name='export_csv'),
]
