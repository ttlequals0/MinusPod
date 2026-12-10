"""Reload flag shared by the model singletons."""
import threading


class ReloadFlagMixin:
    """Reload flag whose read-and-clear and mark counter are atomic; a subclass declares the three fields."""
    _flag_lock: threading.Lock
    _needs_reload: bool
    _reload_marks: int

    @classmethod
    def _take_reload(cls) -> bool:
        with cls._flag_lock:
            force, cls._needs_reload = cls._needs_reload, False
        return force

    @classmethod
    def _mark_reload(cls) -> None:
        with cls._flag_lock:
            cls._needs_reload = True
            cls._reload_marks += 1

    @classmethod
    def _marks_so_far(cls) -> int:
        with cls._flag_lock:
            return cls._reload_marks

    @classmethod
    def _clear_reload_unless_marked(cls, marks: int) -> None:
        # A newer mark is for a model that may still be loading; keep it.
        with cls._flag_lock:
            if cls._reload_marks == marks:
                cls._needs_reload = False
