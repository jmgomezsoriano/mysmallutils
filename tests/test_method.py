import asyncio
import multiprocessing
from threading import Thread
import time
import unittest

from mysutils.method import synchronized


def _worker_process_task(shared_lock, counter_value, iterations: int, delay: float) -> None:
    """Target function executed inside separate processes to verify mutual exclusion."""

    @synchronized(mode="process", lock=shared_lock)
    def increment_shared() -> None:
        current = counter_value.value
        time.sleep(delay)
        counter_value.value = current + 1

    for _ in range(iterations):
        increment_shared()


class SyncCounter:
    """Helper class with sync instance methods."""

    def __init__(self) -> None:
        self.value = 0

    @synchronized
    def increment_with_delay(self, delay: float = 0.05) -> int:
        current = self.value
        time.sleep(delay)
        self.value = current + 1
        return self.value

    @synchronized(mode="thread", reentrant=True)
    def outer_reentrant(self, depth: int = 2) -> int:
        if depth <= 0:
            return self.value
        self.value += 1
        return self.outer_reentrant(depth - 1)


class AsyncCounter:
    """Helper class with async instance methods."""

    def __init__(self) -> None:
        self.value = 0

    @synchronized
    async def increment_async(self, delay: float = 0.05) -> int:
        current = self.value
        await asyncio.sleep(delay)
        self.value = current + 1
        return self.value


class TestSynchronized(unittest.TestCase):
    """Unit tests for @synchronized across functions, methods, threads, async, and processes."""

    def test_instance_method_synchronization_on_same_instance(self) -> None:
        counter = SyncCounter()
        t1 = Thread(target=counter.increment_with_delay, kwargs={"delay": 0.05})
        t2 = Thread(target=counter.increment_with_delay, kwargs={"delay": 0.05})

        t1.start()
        t2.start()
        t1.join()
        t2.join()

        self.assertEqual(counter.value, 2)

    def test_different_instances_do_not_block_each_other(self) -> None:
        obj1 = SyncCounter()
        obj2 = SyncCounter()

        start = time.perf_counter()
        t1 = Thread(target=obj1.increment_with_delay, kwargs={"delay": 0.08})
        t2 = Thread(target=obj2.increment_with_delay, kwargs={"delay": 0.08})

        t1.start()
        t2.start()
        t1.join()
        t2.join()
        elapsed = time.perf_counter() - start

        self.assertEqual(obj1.value, 1)
        self.assertEqual(obj2.value, 1)
        # Si corren en paralelo por instancia, debería tardar bastante menos que 2 * 0.08s
        self.assertLess(elapsed, 0.14)

    def test_standalone_sync_function_synchronization(self) -> None:
        state = {"count": 0, "active": 0, "max_active": 0}

        @synchronized
        def critical_fn(delay: float = 0.04) -> None:
            state["active"] += 1
            state["max_active"] = max(state["max_active"], state["active"])
            time.sleep(delay)
            state["count"] += 1
            state["active"] -= 1

        threads = [Thread(target=critical_fn) for _ in range(4)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()

        self.assertEqual(state["count"], 4)
        self.assertEqual(state["max_active"], 1)

    def test_reentrant_method_with_rlock(self) -> None:
        counter = SyncCounter()
        result = counter.outer_reentrant(depth=3)
        self.assertEqual(result, 3)
        self.assertEqual(counter.value, 3)

    def test_async_function_and_method_synchronization(self) -> None:
        async def run_async_checks() -> tuple[int, int]:
            fn_state = {"count": 0, "active": 0, "max_active": 0}

            @synchronized
            async def critical_coro(delay: float = 0.03) -> None:
                fn_state["active"] += 1
                fn_state["max_active"] = max(fn_state["max_active"], fn_state["active"])
                await asyncio.sleep(delay)
                fn_state["count"] += 1
                fn_state["active"] -= 1

            async_obj = AsyncCounter()
            await asyncio.gather(
                critical_coro(),
                critical_coro(),
                critical_coro(),
                async_obj.increment_async(0.03),
                async_obj.increment_async(0.03),
            )
            self.assertEqual(fn_state["max_active"], 1)
            return fn_state["count"], async_obj.value

        fn_count, obj_count = asyncio.run(run_async_checks())
        self.assertEqual(fn_count, 3)
        self.assertEqual(obj_count, 2)

    def test_external_lock_shared_across_callables(self) -> None:
        external_lock = multiprocessing.Lock() if False else __import__("threading").Lock()
        shared_log: list[str] = []

        @synchronized(lock=external_lock)
        def step_a() -> None:
            shared_log.append("a_start")
            time.sleep(0.04)
            shared_log.append("a_end")

        @synchronized(lock=external_lock)
        def step_b() -> None:
            shared_log.append("b_start")
            shared_log.append("b_end")

        t1 = Thread(target=step_a)
        t2 = Thread(target=step_b)
        t1.start()
        time.sleep(0.01)
        t2.start()
        t1.join()
        t2.join()

        self.assertEqual(shared_log, ["a_start", "a_end", "b_start", "b_end"])

    def test_process_synchronization(self) -> None:
        ctx = multiprocessing.get_context("spawn")
        shared_lock = ctx.Lock()
        counter_value = ctx.Value("i", 0)

        processes = [
            ctx.Process(
                target=_worker_process_task,
                args=(shared_lock, counter_value, 5, 0.01),
            )
            for _ in range(3)
        ]

        for p in processes:
            p.start()
        for p in processes:
            p.join()
            self.assertEqual(p.exitcode, 0)

        self.assertEqual(counter_value.value, 15)


if __name__ == "__main__":
    unittest.main()