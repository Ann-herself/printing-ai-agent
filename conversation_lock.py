from contextlib import contextmanager
from threading import RLock, Lock

_guard = Lock()
_locks = {}


@contextmanager
def conversation_lock(phone):
    with _guard:
        lock, users = _locks.get(phone, (RLock(), 0))
        _locks[phone] = (lock, users + 1)
    try:
        with lock:
            yield
    finally:
        with _guard:
            lock, users = _locks[phone]
            if users == 1:
                del _locks[phone]
            else:
                _locks[phone] = (lock, users - 1)
