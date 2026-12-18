"""Shared base for parent-side handles on models held by the transcription helper."""
import threading

from utils.reload_flag import ReloadFlagMixin


# transcriber imports the model modules, so it is imported here at call time only (and keeps database out of the helper).
def helper_client():
    from transcriber import helper
    return helper.get_client()


def hold_cancellable(lock):
    from transcriber import helper
    return helper.hold_cancellable(lock)


def retry_restarted(call, reload):
    from transcriber import helper
    return helper.retry_restarted(call, reload)


class HelperModelSingleton(ReloadFlagMixin):
    """Unload, loaded-state and reload-mark handling; a subclass sets BACKEND and gets its own lock and flags."""
    BACKEND: str

    def __init_subclass__(cls, **kwargs):
        super().__init_subclass__(**kwargs)
        cls._lock = threading.Lock()
        cls._flag_lock = threading.Lock()
        cls._needs_reload = False
        cls._reload_marks = 0

    @classmethod
    def unload_model(cls) -> bool:
        """Retire the helper holding the model once its decodes end; False if it could not."""
        client = helper_client()
        marks = cls._marks_so_far()
        unloaded = False
        if client.is_loaded(cls.BACKEND):
            if not client.terminate():
                # A load is in flight and produces a fresh model; this unload does nothing.
                return False
            unloaded = True
        cls._clear_reload_unless_marked(marks)
        return unloaded

    @classmethod
    def is_loaded(cls) -> bool:
        return helper_client().is_loaded(cls.BACKEND)

    @classmethod
    def mark_for_reload(cls):
        cls._mark_reload()
