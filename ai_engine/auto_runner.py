import sys
import threading
from django.db import close_old_connections
from django.utils import timezone
from .daily_scheduler import ensure_daily_questions_for_today, ensure_periodic_rotations
from .models import DailyQuestionRun, DailyQuestionSchedule

_LOCK = threading.Lock()
_COMPLETED_DATES = set()
_RUNNING = False
_WATCHER_STARTED = False


def _is_test_process() -> bool:
    return 'test' in sys.argv


def start_periodic_watcher(interval_seconds: int = 60) -> None:
    """Keep a single lightweight daemon watcher that checks for midnight test rollovers."""
    global _WATCHER_STARTED
    if _is_test_process():
        return
    with _LOCK:
        if _WATCHER_STARTED:
            return
        _WATCHER_STARTED = True

    def _watcher():
        import time
        time.sleep(2.0)
        while True:
            try:
                trigger_daily_check_async()
            except Exception:
                pass
            time.sleep(interval_seconds)

    threading.Thread(target=_watcher, name='daily-ai-midnight-watcher', daemon=True).start()


def trigger_daily_check_async() -> None:
    """
    Non-blocking background check that ensures today's daily (1d), subject-wise (3d),
    and chapter-wise (7d) periodic AI tests are generated and rotated automatically.
    """
    global _RUNNING
    if _is_test_process():
        return

    today = timezone.localdate()
    if today in _COMPLETED_DATES:
        return

    with _LOCK:
        if _RUNNING or today in _COMPLETED_DATES:
            return
        try:
            schedule = DailyQuestionSchedule.get_solo()
            if not schedule.is_enabled:
                return
            existing = DailyQuestionRun.objects.filter(run_date=today).first()
            daily_done = bool(existing and existing.status != DailyQuestionRun.RunStatus.FAILED and existing.questions_generated > 0)
            sub_done = bool(schedule.last_subject_run_date and (today - schedule.last_subject_run_date).days < 3)
            ch_done = bool(schedule.last_chapter_run_date and (today - schedule.last_chapter_run_date).days < 7)
            if daily_done and sub_done and ch_done:
                _COMPLETED_DATES.add(today)
                return
        except Exception:
            return
        _RUNNING = True

    def _worker():
        global _RUNNING
        try:
            close_old_connections()
            run_rec, _ = ensure_daily_questions_for_today(
                triggered_by=DailyQuestionRun.TriggerSource.AUTO,
            )
            ensure_periodic_rotations()
            if run_rec and run_rec.status != DailyQuestionRun.RunStatus.FAILED and run_rec.questions_generated > 0:
                _COMPLETED_DATES.add(today)
        except Exception:
            pass
        finally:
            close_old_connections()
            with _LOCK:
                _RUNNING = False

    thread = threading.Thread(target=_worker, name='daily-ai-test-sync', daemon=True)
    thread.start()
