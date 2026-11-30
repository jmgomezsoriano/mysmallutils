import asyncio
import functools
import inspect
import multiprocessing
import threading
from typing import Any, Callable, Literal, Optional, TypeVar, overload
from weakref import WeakKeyDictionary

F = TypeVar("F", bound=Callable[..., Any])
SyncMode = Literal["auto", "thread", "process", "async"]


class _BaseSynchronized:
    """Base descriptor handling lock resolution for functions and methods."""

    def __init__(
        self,
        func: Callable[..., Any],
        mode: SyncMode = "auto",
        reentrant: bool = False,
        lock: Optional[Any] = None,
    ) -> None:
        self._func = func
        self._mode = mode
        self._reentrant = reentrant
        self._external_lock = lock
        self._meta_lock = threading.Lock()

        # Lock para funciones sueltas (sin instancia)
        self._func_lock: Optional[Any] = None
        # Locks por instancia para métodos (síncronos: thread/process)
        self._instance_locks: WeakKeyDictionary[Any, Any] = WeakKeyDictionary()
        # Locks por event loop e instancia/función (asíncronos: asyncio.Lock)
        self._async_locks: WeakKeyDictionary[asyncio.AbstractEventLoop, WeakKeyDictionary[Any, asyncio.Lock]] = (
            WeakKeyDictionary()
        )

        functools.update_wrapper(self, func)

    def _create_sync_lock(self) -> Any:
        if self._mode == "process":
            return multiprocessing.RLock() if self._reentrant else multiprocessing.Lock()
        return threading.RLock() if self._reentrant else threading.Lock()

    def _get_sync_lock(self, instance: Any = None) -> Any:
        if self._external_lock is not None:
            return self._external_lock

        # En modo proceso, un lock dinámico por instancia no se comparte entre procesos
        if instance is None or self._mode == "process":
            with self._meta_lock:
                if self._func_lock is None:
                    self._func_lock = self._create_sync_lock()
                return self._func_lock

        with self._meta_lock:
            lock = self._instance_locks.get(instance)
            if lock is None:
                lock = self._create_sync_lock()
                self._instance_locks[instance] = lock
            return lock

    def _get_async_lock(self, owner: Any) -> asyncio.Lock:
        loop = asyncio.get_running_loop()
        with self._meta_lock:
            loop_locks = self._async_locks.get(loop)
            if loop_locks is None:
                loop_locks = WeakKeyDictionary()
                self._async_locks[loop] = loop_locks

            lock = loop_locks.get(owner)
            if lock is None:
                lock = asyncio.Lock()
                loop_locks[owner] = lock
            return lock


class _SyncSynchronized(_BaseSynchronized):
    """Descriptor for synchronous functions and methods."""

    def __call__(self, *args: Any, **kwargs: Any) -> Any:
        lock = self._get_sync_lock(instance=None)
        with lock:
            return self._func(*args, **kwargs)

    def __get__(self, instance: Any, owner: Any = None) -> Any:
        if instance is None:
            return self

        @functools.wraps(self._func)
        def bound_wrapper(*args: Any, **kwargs: Any) -> Any:
            lock = self._get_sync_lock(instance=instance)
            with lock:
                return self._func(instance, *args, **kwargs)

        return bound_wrapper


class _AsyncSynchronized(_BaseSynchronized):
    """Descriptor for asynchronous functions and methods."""

    async def _run_with_lock(self, owner: Any, call: Callable[[], Any]) -> Any:
        # Si se fuerza lock externo, thread o process en una corrutina,
        # se adquiere en un hilo aparte para no bloquear el event loop.
        if self._external_lock is not None or self._mode in {"thread", "process"}:
            lock = self._get_sync_lock(instance=None if owner is self._func else owner)
            await asyncio.to_thread(lock.acquire)
            try:
                return await call()
            finally:
                lock.release()

        lock = self._get_async_lock(owner)
        async with lock:
            return await call()

    async def __call__(self, *args: Any, **kwargs: Any) -> Any:
        return await self._run_with_lock(self._func, lambda: self._func(*args, **kwargs))

    def __get__(self, instance: Any, owner: Any = None) -> Any:
        if instance is None:
            return self

        @functools.wraps(self._func)
        async def bound_wrapper(*args: Any, **kwargs: Any) -> Any:
            return await self._run_with_lock(instance, lambda: self._func(instance, *args, **kwargs))

        return bound_wrapper


@overload
def synchronized(func: F) -> F: ...


@overload
def synchronized(
    func: None = None,
    *,
    mode: SyncMode = "auto",
    reentrant: bool = False,
    lock: Optional[Any] = None,
) -> Callable[[F], F]: ...


def synchronized(
    func: Optional[Callable[..., Any]] = None,
    *,
    mode: SyncMode = "auto",
    reentrant: bool = False,
    lock: Optional[Any] = None,
) -> Any:
    def decorator(target: Callable[..., Any]) -> Any:
        is_async = inspect.iscoroutinefunction(target)
        if mode == "async" and not is_async:
            raise TypeError("mode='async' can only be used with 'async def' functions or methods.")

        wrapper_cls = _AsyncSynchronized if is_async else _SyncSynchronized
        return wrapper_cls(target, mode=mode, reentrant=reentrant, lock=lock)

    if func is not None:
        return decorator(func)
    return decorator
