"""Warm Serum processes. A stalled/crashed VST cannot hang subsequent trials."""

import atexit
import multiprocessing as mp
import os
from collections import OrderedDict
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Lock


def _worker(channel, plugin):
    # Keep native plugin logging off the MCP stdio transport.
    os.dup2(2, 1)
    from .vst import Instrument

    try:
        instrument = Instrument(plugin)
        channel.send((True, None))
        while True:
            request = channel.recv()
            if request is None:
                break
            try:
                channel.send((True, instrument.render(*request)))
            except Exception as error:
                channel.send((False, str(error)))
                break
    except EOFError:
        pass
    except Exception as error:
        channel.send((False, str(error)))
    finally:
        channel.close()


class Host:
    def __init__(self, plugin, *, target=_worker, timeout=60):
        self.plugin = plugin
        self.target = target
        self.timeout = timeout
        self.process = None

    def close(self):
        if self.process:
            self.channel.close()
            self.process.join(0.3)
            if self.process.is_alive():
                self.process.kill()
                self.process.join(2)
            self.process = None

    def render(self, request):
        starting = not self.process or not self.process.is_alive()
        if starting:
            self.close()
            ctx = mp.get_context("spawn")
            self.channel, child = ctx.Pipe()
            process = ctx.Process(target=self.target, args=(child, self.plugin), daemon=True)
            process.start()
            child.close()
            self.process = process
        try:
            if starting:
                if not self.channel.poll(self.timeout):
                    raise TimeoutError("Serum startup timeout. Check plugin activation")
                ready, detail = self.channel.recv()
                if not ready:
                    raise RuntimeError(f"Serum startup failed: {detail}")
            self.channel.send(request)
            if not self.channel.poll(self.timeout):
                raise TimeoutError("Serum timeout. Check activation and plugin dialogs")
            ok, result = self.channel.recv()
            if not ok:
                raise RuntimeError(f"Serum rejected trial: {result}")
            return result
        except (EOFError, BrokenPipeError, ConnectionError) as error:
            self.close()
            raise RuntimeError("Serum host exited, retry with a known-good patch") from error
        except Exception:
            self.close()
            raise


class Pool:
    def __init__(self, hosts):
        self.hosts = hosts
        self.lock = Lock()
        self.cache = OrderedDict()

    def close(self):
        for host in self.hosts:
            host.close()

    def render(self, jobs, *, fresh=False):
        with self.lock:
            result = {k: self.cache[k] for k in jobs if k in self.cache and not fresh}
            pending = [k for k in jobs if k not in result]
            count = min(len(pending), len(self.hosts))

            def run(i):
                return {k: self.hosts[i].render(jobs[k]) for k in pending[i::count]}

            if count:
                with ThreadPoolExecutor(max_workers=count) as executor:
                    for group in executor.map(run, range(count)):
                        result.update(group)
            for k, audio in result.items():
                self.cache[k] = audio
                self.cache.move_to_end(k)
            while sum(x.nbytes for x in self.cache.values()) > 64 * 1024**2:
                self.cache.popitem(last=False)
            return result, {
                "renders": len(pending),
                "cache_hits": len(jobs) - len(pending),
                "workers_used": count,
            }


def make_pool():
    path = os.getenv("SERUM_VST3_PATH", "/Library/Audio/Plug-Ins/VST3/Serum2.vst3")
    if not Path(path).exists():
        raise ValueError("Set SERUM_VST3_PATH to an installed Serum 2 instrument")
    workers = int(os.getenv("SERUM_AUDITION_WORKERS", "1"))
    if workers not in (1, 2, 3, 4):
        raise ValueError("SERUM_AUDITION_WORKERS must be 1..4")
    pool = Pool([Host(path) for _ in range(workers)])
    atexit.register(pool.close)
    return pool
