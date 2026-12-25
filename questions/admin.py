from django.contrib import admin
from .models import Chapter, Question, QuestionOption, Subject, Topic

admin.site.register(Subject)
admin.site.register(Chapter)
admin.site.register(Topic)


class QuestionOptionInline(admin.TabularInline):
    model = QuestionOption
    extra = 0


@admin.register(Question)
class QuestionAdmin(admin.ModelAdmin):
    list_display = ('id', 'subject', 'chapter', 'question_type', 'difficulty', 'source', 'approval_status', 'is_active')
    list_filter = ('subject', 'question_type', 'difficulty', 'source', 'approval_status')
    inlines = [QuestionOptionInline]
