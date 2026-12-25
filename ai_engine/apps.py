import os
import sys
import threading
from django.apps import AppConfig


class AiEngineConfig(AppConfig):
    name = 'ai_engine'

    def ready(self):
        # Run an automatic daily check when the web server boots (never during tests/migrations)
        if 'runserver' in sys.argv and os.environ.get('RUN_MAIN') == 'true':
            from .auto_runner import trigger_daily_check_async
            threading.Timer(2.0, trigger_daily_check_async).start()
