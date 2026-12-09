"""Capture provider replies and enforce a shared evaluation budget."""
import fcntl
import json
import os
import sys
from concurrent.futures import Future
from contextlib import ExitStack, contextmanager
from dataclasses import dataclass, field
from decimal import Decimal
from functools import partial
from hashlib import sha256
from pathlib import Path
from tempfile import NamedTemporaryFile
from threading import Lock
from time import perf_counter
from unittest.mock import patch


PRIVATE_EVALS = Path(__file__).resolve().parents[3] / "data" / "evals"
RECORDING_METADATA = "recording.json"
FORMAT_VERSION = 2


def private_path(path):
    path = path.resolve()
    if not path.is_relative_to(PRIVATE_EVALS):
        raise ValueError("Write private evaluation data under the repository's data/evals/ directory.")
    return path


def write_atomic(path, write, *, replace=True):
    path.parent.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent, delete=False) as file:
        temp = file.name
        try:
            write(file)
            file.close()
            if replace:
                os.replace(temp, path)
            else:
                os.link(temp, path)
        finally:
            if os.path.exists(temp):
                os.unlink(temp)


def dump_json(data, file, *, rows=False):
    """Write compact JSON. With rows, each top-level key and list item gets its own line so diffs stay readable."""
    def encode(value):
        return json.dumps(value, ensure_ascii=False, allow_nan=False, separators=(",", ":"))
    if not rows or not isinstance(data, dict):
        file.write(encode(data))
        return
    parts = []
    for key, value in data.items():
        body = ("[\n" + ",\n".join(encode(item) for item in value) + "\n]") if isinstance(value, list) and value else encode(value)
        parts.append(f"{encode(key)}:{body}")
    file.write("{\n" + ",\n".join(parts) + "\n}\n")


def write_json(path, data, *, replace=True, rows=False):
    write_atomic(path, lambda file: dump_json(data, file, rows=rows), replace=replace)


def recording_metadata(directory):
    for name in (RECORDING_METADATA, "report.json"):
        path = directory / name
        if path.is_file():
            data = json.loads(path.read_text(encoding="utf-8"))
            if not isinstance(data, dict):
                raise ValueError(f"Expected a JSON object in {path}.")
            return data if name == RECORDING_METADATA else data.get("header", {})
    return {}


@contextmanager
def eval_exa_key():
    """Evals never spend the production Exa key. Without ROLEWATCH_EVAL_EXA_API_KEY, Exa is off for the block."""
    key = os.getenv("ROLEWATCH_EVAL_EXA_API_KEY", "")
    if not key:
        print("ROLEWATCH_EVAL_EXA_API_KEY is not set, so Exa is off for this run.", file=sys.stderr)
    with patch.dict(os.environ, {"EXA_API_KEY": key}):
        yield


@contextmanager
def locked_directory(directory):
    directory = directory.resolve()
    with ExitStack() as locks:
        # Shared ancestor locks allow sibling writers and prevent a writer from replacing a subtree in use.
        for path in (*reversed(directory.parents), directory):
            path.mkdir(mode=0o700, exist_ok=True)
            lock = os.open(path, os.O_RDONLY | os.O_DIRECTORY)
            locks.callback(os.close, lock)
            mode = fcntl.LOCK_EX if path == directory else fcntl.LOCK_SH
            try:
                fcntl.flock(lock, mode | fcntl.LOCK_NB)
            except BlockingIOError as exc:
                raise ValueError(f"{path} is already being written.") from exc
            if not os.path.samestat(os.fstat(lock), path.stat()):
                raise ValueError(f"{path} changed while acquiring its lock. Retry with the current directory.")
        yield


class CaseStopped(RuntimeError):
    pass


class BudgetExhausted(CaseStopped):
    status = "budget_exhausted"


class RecordingMissing(CaseStopped):
    status = "needs_recording"


@dataclass
class CaseCalls:
    case_id: str
    calls: list = field(default_factory=list)
    stopped: CaseStopped | None = None


class Recorder:
    def __init__(self, mode="live", directory=None, *, max_usd=None, max_calls=None, shared_replies=False, private=False):
        self.mode = mode
        self.directory = directory
        self.max_usd = max_usd
        self.max_calls = max_calls
        self.shared_replies = mode == "cache" or shared_replies
        self.private = private
        self.spent = Decimal(0)
        self.held = Decimal(0)
        self.unreported = Decimal(0)
        self.attempts = 0
        self.lock = Lock()
        self.pending = {}
        self.searches = {}

    @contextmanager
    def capture(self, providers, *, overrides=None, allow_recording_seed=False):
        if self.mode not in ("cache", "record"):
            yield
            return
        directory = private_path(self.directory) if self.private else self.directory
        with locked_directory(directory):
            if (directory / "cases.json").is_file():
                raise ValueError(f"{directory} is a dataset directory. Store provider replies separately.")
            if self.private:
                for name in (RECORDING_METADATA, "report.json"):
                    private_path(directory / name)
            metadata = recording_metadata(directory)
            shared = metadata.get("shared_replies", metadata.get("mode") == "cache")
            if not metadata and not any(directory.glob("*/*/*.json")):
                shared = self.shared_replies or any(len(path.stem) == 64 for path in directory.glob("*/*.json"))
            manifest = directory / RECORDING_METADATA
            if self.mode == "record":
                if shared:
                    raise ValueError(f"{directory} is a shared reply cache. Record into a separate directory.")
                self.save(manifest, {"format_version": FORMAT_VERSION,
                                     "providers": sorted(providers), "overrides": overrides or {},
                                     "shared_replies": False})
            elif shared:
                updated = metadata | {"format_version": FORMAT_VERSION,
                                      "providers": sorted(set(providers) | set(metadata.get("providers", ()))),
                                      "shared_replies": True}
                if updated != metadata:
                    self.save(manifest, updated)
            elif not allow_recording_seed:
                raise ValueError(f"{directory} is a per-case recording. Use a separate directory for the reply cache.")
            yield

    def observe(self, case, provider, step, request, maximum, live_call):
        path = None
        # Object field order matters for prompts and Jev choices.
        key = sha256(json.dumps([provider, request], ensure_ascii=False, allow_nan=False).encode()).hexdigest()
        if self.directory is not None:
            path = self.directory / step / f"{key}.json"
            if not self.shared_replies:
                case_key = sha256(case.case_id.encode()).hexdigest()
                path = path.with_suffix("") / f"{case_key}.{len(case.calls)}.json"
            if self.private:
                private_path(path)
        measurement = {"provider": provider, "step": step, "model": request.get("model")}
        dispatch = partial(self.dispatch, case, measurement, maximum, live_call)
        try:
            if self.mode == "replay":
                try:
                    reply = json.loads(path.read_text(encoding="utf-8"))
                except FileNotFoundError:
                    raise RecordingMissing(str(path.relative_to(self.directory))) from None
            elif self.mode == "cache":
                reply = self.cache_reply(path, dispatch)
            else:
                # Production saves the headquarters search per company, so a run pays for it once, not once per case.
                # A budget arm must pay for its own searches, so only this step is shared across cases.
                reply = self.once(key, dispatch) if (provider, step) == ("exa", "eligibility_research") else dispatch()
                if path is not None:
                    self.save(path, reply)
        except CaseStopped as exc:
            case.stopped = exc
            raise
        case.calls.append({**measurement, **{field: reply.get(field) for field in
                                            ("dollars", "latency_ms", "input_tokens", "output_tokens")}})
        return reply

    def once(self, key, dispatch):
        """The reply of the first identical request in this run. Later identical requests cost nothing."""
        with self.lock:
            waiting = self.searches.get(key)
            if waiting is None:
                owner = self.searches[key] = Future()
        if waiting is not None:
            return {**waiting.result(), "dollars": 0, "latency_ms": 0}
        try:
            owner.set_result(reply := dispatch())
            return reply
        except Exception as exc:
            owner.set_exception(exc)
            with self.lock:
                del self.searches[key]
            raise

    def cache_reply(self, path, dispatch):
        owner = None
        with self.lock:
            waiting = self.pending.get(path)
            if waiting is None and not path.is_file():
                owner = self.pending[path] = Future()
        if waiting is not None:
            return waiting.result()
        if owner is None:
            return json.loads(path.read_text(encoding="utf-8"))
        try:
            # A shared cache can start from an existing recording of this request.
            recorded_request = path.with_suffix("")
            if self.private:
                private_path(recorded_request)
            seed = min(recorded_request.glob("*.json"), default=None)
            if seed and self.private:
                private_path(seed)
            reply = json.loads(seed.read_text(encoding="utf-8")) if seed else dispatch()
            self.save(path, reply)
            owner.set_result(reply)
            return reply
        except Exception as exc:
            owner.set_exception(exc)
            raise
        finally:
            with self.lock:
                del self.pending[path]

    def dispatch(self, case, measurement, maximum, live_call):
        if maximum is None:
            raise ValueError("Provider reservation pricing is missing.")
        maximum = Decimal(str(maximum))
        if not maximum.is_finite() or maximum < 0:
            raise ValueError("Provider reservation pricing must be finite and nonnegative.")
        with self.lock:
            if self.max_calls is not None and self.attempts >= self.max_calls:
                raise BudgetExhausted("call_budget_exhausted")
            if self.max_usd is not None and self.spent + self.unreported + self.held + maximum > self.max_usd:
                raise BudgetExhausted("dollar_budget_exhausted")
            self.attempts += 1
            self.held += maximum
        actual = None
        started = perf_counter()
        try:
            reply = live_call()
            if reply.get("dollars") is not None:
                actual = Decimal(str(reply["dollars"]))
                if not actual.is_finite() or actual < 0:
                    actual = None
                    raise ValueError("Provider reported invalid cost.")
            return reply
        except Exception:
            case.calls.append({**measurement, "dollars": None, "latency_ms": (perf_counter() - started) * 1_000,
                               "input_tokens": None, "output_tokens": None})
            raise
        finally:
            with self.lock:
                self.held -= maximum
                if actual is None:
                    # A failed or unmetered request may still be billed.
                    self.unreported += maximum
                else:
                    self.spent += actual

    @staticmethod
    def save(path, reply, *, replace=True):
        write_json(path, reply, replace=replace)
