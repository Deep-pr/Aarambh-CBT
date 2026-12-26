import os
import sys
import threading
from django.apps import AppConfig


class AiEngineConfig(AppConfig):
    name = 'ai_engine'

    def ready(self):
        # Run an automatic daily check when the web server boots and watch midnight rollovers
        if 'runserver' in sys.argv and os.environ.get('RUN_MAIN') == 'true':
            from .auto_runner import start_periodic_watcher
            start_periodic_watcher()
