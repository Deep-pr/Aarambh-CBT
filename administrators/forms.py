from decimal import Decimal, InvalidOperation
from django import forms
from ai_engine.models import DailyQuestionSchedule
from examinations.models import Examination, ExaminationSection
from questions.models import Chapter, Question, Subject, Topic


class SubjectForm(forms.ModelForm):
    class Meta:
        model = Subject
        fields = ['name', 'code', 'display_order', 'description', 'is_active']


class ChapterForm(forms.ModelForm):
    class Meta:
        model = Chapter
        fields = ['subject', 'name', 'code', 'exam_relevance', 'class_level', 'display_order', 'is_active']


class TopicForm(forms.ModelForm):
    class Meta:
        model = Topic
        fields = ['chapter', 'name', 'is_active']


class QuestionForm(forms.ModelForm):
    option_a = forms.CharField(required=False, widget=forms.Textarea(attrs={'rows': 2}))
    option_b = forms.CharField(required=False, widget=forms.Textarea(attrs={'rows': 2}))
    option_c = forms.CharField(required=False, widget=forms.Textarea(attrs={'rows': 2}))
    option_d = forms.CharField(required=False, widget=forms.Textarea(attrs={'rows': 2}))
    correct_single_option = forms.ChoiceField(
        required=False,
        choices=[('A', 'Option A'), ('B', 'Option B'), ('C', 'Option C'), ('D', 'Option D')],
    )
    correct_multi_options = forms.MultipleChoiceField(
        required=False,
        choices=[('A', 'A'), ('B', 'B'), ('C', 'C'), ('D', 'D')],
        widget=forms.CheckboxSelectMultiple,
    )
    correct_numerical_value = forms.CharField(required=False)
    numerical_tolerance = forms.DecimalField(required=False, initial=0.02, max_digits=6, decimal_places=3)
    match_column_a = forms.CharField(
        required=False,
        widget=forms.Textarea(attrs={'rows': 4, 'placeholder': '(P) Item 1\n(Q) Item 2\n(R) Item 3\n(S) Item 4'}),
    )
    match_column_b = forms.CharField(
        required=False,
        widget=forms.Textarea(attrs={'rows': 4, 'placeholder': '(1) Match 1\n(2) Match 2\n(3) Match 3\n(4) Match 4'}),
    )

    class Meta:
        model = Question
        fields = [
            'exam_type',
            'subject',
            'chapter',
            'topic',
            'question_type',
            'difficulty',
            'comprehension_passage',
            'statement',
            'diagram_svg',
            'image',
            'explanation',
            'positive_marks',
            'negative_marks',
            'approval_status',
            'is_active',
        ]
        widgets = {
            'comprehension_passage': forms.Textarea(attrs={'rows': 3}),
            'statement': forms.Textarea(attrs={'rows': 4}),
            'diagram_svg': forms.Textarea(attrs={'rows': 4, 'placeholder': '<svg viewBox="0 0 320 200" xmlns="http://www.w3.org/2000/svg">...</svg>'}),
            'explanation': forms.Textarea(attrs={'rows': 3}),
        }

    def clean(self):
        cleaned = super().clean()
        subject = cleaned.get('subject')
        chapter = cleaned.get('chapter')
        topic = cleaned.get('topic')
        qtype = cleaned.get('question_type')

        if subject and chapter and chapter.subject_id != subject.id:
            self.add_error('chapter', 'Selected chapter does not belong to the chosen subject.')
        if chapter and topic and topic.chapter_id != chapter.id:
            self.add_error('topic', 'Selected topic does not belong to the chosen chapter.')

        if qtype in {Question.QuestionType.COMPREHENSION, Question.QuestionType.PARAGRAPH}:
            if not (cleaned.get('comprehension_passage') or '').strip():
                self.add_error('comprehension_passage', 'A passage is required for Comprehension/Paragraph questions.')

        if qtype in {
            Question.QuestionType.SINGLE_MCQ,
            Question.QuestionType.MULTI_MCQ,
            Question.QuestionType.MATCH,
            Question.QuestionType.ASSERTION_REASON,
            Question.QuestionType.COMPREHENSION,
            Question.QuestionType.PARAGRAPH,
        }:
            for field_name, label in (('option_a', 'A'), ('option_b', 'B'), ('option_c', 'C'), ('option_d', 'D')):
                if not (cleaned.get(field_name) or '').strip():
                    self.add_error(field_name, f'Option {label} text is required for this question type.')
            if qtype == Question.QuestionType.MULTI_MCQ and not cleaned.get('correct_multi_options'):
                self.add_error('correct_multi_options', 'Select at least one correct option for Multiple Correct MCQ.')
            if qtype == Question.QuestionType.MATCH:
                col_a = [l.strip() for l in (cleaned.get('match_column_a') or '').splitlines() if l.strip()]
                col_b = [l.strip() for l in (cleaned.get('match_column_b') or '').splitlines() if l.strip()]
                if not col_a or not col_b:
                    self.add_error('match_column_a', 'Provide both Column I and Column II items for Match the Following.')
        elif qtype == Question.QuestionType.NUMERICAL:
            raw_val = (cleaned.get('correct_numerical_value') or '').strip()
            try:
                Decimal(raw_val)
            except (InvalidOperation, ValueError):
                self.add_error('correct_numerical_value', 'Enter a valid decimal number for Numerical Value questions.')
        elif qtype == Question.QuestionType.INTEGER:
            raw_val = (cleaned.get('correct_numerical_value') or '').strip()
            try:
                dec = Decimal(raw_val)
                if dec != dec.to_integral_value():
                    self.add_error('correct_numerical_value', 'Integer Type questions require a whole integer answer.')
            except (InvalidOperation, ValueError):
                self.add_error('correct_numerical_value', 'Enter a valid integer value.')

        return cleaned


class AIGenerationForm(forms.Form):
    exam_type = forms.ChoiceField(choices=[
        ('JEE_MAIN', 'JEE Main'),
        ('JEE_ADVANCED', 'JEE Advanced'),
        ('NEET', 'NEET UG'),
    ])
    subject = forms.ModelChoiceField(queryset=Subject.objects.filter(is_active=True))
    chapter = forms.ModelChoiceField(queryset=Chapter.objects.filter(is_active=True))
    topic = forms.ModelChoiceField(queryset=Topic.objects.filter(is_active=True), required=False)
    difficulty = forms.ChoiceField(choices=Question.Difficulty.choices)
    question_type = forms.ChoiceField(choices=Question.QuestionType.choices)
    count = forms.IntegerField(min_value=1, max_value=20, initial=3)
    positive_marks = forms.DecimalField(max_digits=5, decimal_places=2, initial=4.00)
    negative_marks = forms.DecimalField(max_digits=5, decimal_places=2, initial=1.00)

    def clean(self):
        cleaned = super().clean()
        subject = cleaned.get('subject')
        chapter = cleaned.get('chapter')
        topic = cleaned.get('topic')
        if subject and chapter and chapter.subject_id != subject.id:
            self.add_error('chapter', 'Selected chapter does not belong to the chosen subject.')
        if chapter and topic and topic.chapter_id != chapter.id:
            self.add_error('topic', 'Selected topic does not belong to the chosen chapter.')
        return cleaned


class ExaminationForm(forms.ModelForm):
    class Meta:
        model = Examination
        fields = [
            'title',
            'code',
            'exam_type',
            'test_category',
            'subject',
            'chapter',
            'description',
            'instructions',
            'duration_minutes',
            'allow_resume',
            'max_resume_count',
            'shuffle_questions',
            'results_published_to_students',
            'auto_release_at',
            'show_solutions_to_students',
            'scheduled_start',
            'scheduled_end',
            'status',
            'is_active',
        ]
        widgets = {
            'description': forms.Textarea(attrs={'rows': 2}),
            'instructions': forms.Textarea(attrs={'rows': 4}),
            'auto_release_at': forms.DateTimeInput(format='%Y-%m-%dT%H:%M', attrs={'type': 'datetime-local'}),
            'scheduled_start': forms.DateTimeInput(format='%Y-%m-%dT%H:%M', attrs={'type': 'datetime-local'}),
            'scheduled_end': forms.DateTimeInput(format='%Y-%m-%dT%H:%M', attrs={'type': 'datetime-local'}),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        dt_formats = ['%Y-%m-%dT%H:%M', '%Y-%m-%d %H:%M:%S', '%Y-%m-%d %H:%M']
        for dt_field in ('auto_release_at', 'scheduled_start', 'scheduled_end'):
            self.fields[dt_field].input_formats = dt_formats

    def clean(self):
        cleaned = super().clean()
        subject = cleaned.get('subject')
        chapter = cleaned.get('chapter')
        start = cleaned.get('scheduled_start')
        end = cleaned.get('scheduled_end')
        if subject and chapter and chapter.subject_id != subject.id:
            self.add_error('chapter', 'Selected chapter does not belong to the chosen subject.')
        if start and end and end <= start:
            self.add_error('scheduled_end', 'Scheduled end time must be after the scheduled start time.')
        return cleaned


class ExaminationSectionForm(forms.ModelForm):
    class Meta:
        model = ExaminationSection
        fields = [
            'name',
            'subject',
            'question_type',
            'display_order',
            'positive_marks',
            'negative_marks',
            'partial_marking',
            'max_attemptable_questions',
            'instructions',
        ]
        widgets = {
            'instructions': forms.Textarea(attrs={'rows': 2}),
        }


class AIExamBuilderForm(forms.Form):
    title = forms.CharField(max_length=200)
    code = forms.CharField(max_length=40)
    exam_type = forms.ChoiceField(choices=Examination.ExamType.choices, initial=Examination.ExamType.JEE_MAIN)
    test_category = forms.ChoiceField(choices=Examination.TestCategory.choices, initial=Examination.TestCategory.FULL_LENGTH)
    subject = forms.ModelChoiceField(queryset=Subject.objects.filter(is_active=True), required=False)
    chapter = forms.ModelChoiceField(queryset=Chapter.objects.filter(is_active=True), required=False)
    difficulty = forms.ChoiceField(choices=Question.Difficulty.choices, initial=Question.Difficulty.MODERATE)
    question_type = forms.ChoiceField(choices=Question.QuestionType.choices, initial=Question.QuestionType.SINGLE_MCQ)
    questions_per_subject = forms.IntegerField(min_value=1, max_value=10, initial=5)
    duration_minutes = forms.IntegerField(min_value=10, max_value=360, initial=180)
    positive_marks = forms.DecimalField(max_digits=5, decimal_places=2, initial=4.00)
    negative_marks = forms.DecimalField(max_digits=5, decimal_places=2, initial=1.00)
    partial_marking = forms.BooleanField(required=False, initial=False)


class DailyScheduleForm(forms.ModelForm):
    daily_exam_questions = forms.IntegerField(
        min_value=3,
        max_value=90,
        initial=15,
        widget=forms.NumberInput(attrs={'class': 'platform-input w-full text-center font-mono font-bold', 'min': 3, 'max': 90}),
    )
    subject_exam_questions = forms.IntegerField(
        min_value=1,
        max_value=50,
        initial=10,
        widget=forms.NumberInput(attrs={'class': 'platform-input w-full text-center font-mono font-bold', 'min': 1, 'max': 50}),
    )
    chapter_exam_questions = forms.IntegerField(
        min_value=1,
        max_value=50,
        initial=5,
        widget=forms.NumberInput(attrs={'class': 'platform-input w-full text-center font-mono font-bold', 'min': 1, 'max': 50}),
    )

    class Meta:
        model = DailyQuestionSchedule
        fields = [
            'is_enabled',
            'exam_rotation',
            'questions_per_subject',
            'daily_exam_questions',
            'subject_exam_questions',
            'chapter_exam_questions',
            'auto_create_daily_draft_exam',
            'auto_publish_daily_test',
        ]
        widgets = {
            'exam_rotation': forms.Select(attrs={'class': 'platform-input w-full'}),
            'questions_per_subject': forms.NumberInput(attrs={'class': 'platform-input w-full', 'min': 1, 'max': 15}),
        }

