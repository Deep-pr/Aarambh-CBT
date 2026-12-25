from django.contrib import admin
from .models import Examination, ExaminationAttempt, ExaminationQuestion, ExaminationSection, StudentAnswer

admin.site.register(Examination)
admin.site.register(ExaminationSection)
admin.site.register(ExaminationQuestion)
admin.site.register(ExaminationAttempt)
admin.site.register(StudentAnswer)
