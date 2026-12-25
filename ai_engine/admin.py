from django.contrib import admin
from .models import AIQuestionGeneration, DailyQuestionRun, DailyQuestionSchedule

admin.site.register(AIQuestionGeneration)
admin.site.register(DailyQuestionSchedule)
admin.site.register(DailyQuestionRun)
