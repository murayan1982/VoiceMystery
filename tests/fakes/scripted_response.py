"""Ordered responses with explicit, bounded control of held calls."""

from collections import deque
from dataclasses import dataclass, field
from math import isfinite
from threading import Condition, Event, Lock
from typing import Generic, Iterable, Mapping, Protocol, TypeVar

from bridge.provider_contract import LLMRole, ProviderResult, ResultStatus


class ScriptedResponseError(RuntimeError):
    """The test script is exhausted or failed to release a held response."""


class ResponseGate:
    """One held response with explicit release, cancellation, and teardown."""

    def __init__(
        self, *, wait_timeout: float = 5.0, deliver_after_cancel: bool = False
    ) -> None:
        if not isfinite(wait_timeout) or wait_timeout <= 0:
            raise ValueError("A response gate requires a finite, positive wait limit.")
        self._wait_timeout = wait_timeout
        self._deliver_after_cancel = deliver_after_cancel
        self._condition = Condition()
        self._started = Event()
        self._registered = False
        self._released = False
        self._cancelled = False
        self._closed = False

    def wait_until_started(self) -> bool:
        return self._started.wait(self._wait_timeout)

    def _register(self) -> None:
        with self._condition:
            if self._registered:
                raise ScriptedResponseError("A response gate may only be registered once.")
            self._registered = True

    def release(self) -> None:
        with self._condition:
            self._released = True
            self._condition.notify_all()

    def cancel(self) -> None:
        with self._condition:
            self._cancelled = True
            self._condition.notify_all()

    def close(self) -> None:
        """Wake a held test worker even when delayed delivery was requested."""
        with self._condition:
            self._closed = True
            self._condition.notify_all()

    def _stop_waiting(self) -> bool:
        return (
            self._released
            or self._closed
            or (self._cancelled and not self._deliver_after_cancel)
        )

    def _await_delivery(self) -> bool:
        with self._condition:
            self._started.set()
            if not self._condition.wait_for(self._stop_waiting, self._wait_timeout):
                raise ScriptedResponseError("Held response reached its test wait limit.")
            return not (
                self._closed or (self._cancelled and not self._deliver_after_cancel)
            )


_Value = TypeVar("_Value")


@dataclass(frozen=True, slots=True)
class ScriptedResponse(Generic[_Value]):
    status: ResultStatus
    value: _Value | None = field(default=None, repr=False)
    gate: ResponseGate | None = field(default=None, repr=False)

    def resolve(self, request_id: str) -> ProviderResult[_Value]:
        if self.gate is not None and not self.gate._await_delivery():
            return ProviderResult(request_id, ResultStatus.CANCELLED)
        return ProviderResult(request_id, self.status, self.value)


class _CorrelatedRequest(Protocol):
    @property
    def request_id(self) -> str:
        ...


_Request = TypeVar("_Request", bound=_CorrelatedRequest)


class ResponseScript(Generic[_Request, _Value]):
    """Per-instance response queues and in-memory call history."""

    def __init__(
        self, responses: Mapping[LLMRole | None, Iterable[ScriptedResponse[_Value]]]
    ) -> None:
        self._queues = {role: deque(items) for role, items in responses.items()}
        for queue in self._queues.values():
            for response in queue:
                if response.gate is not None:
                    response.gate._register()
        self._calls: list[_Request] = []
        self._lock = Lock()

    @property
    def calls(self) -> tuple[_Request, ...]:
        with self._lock:
            return tuple(self._calls)

    def next_result(
        self, request: _Request, *, role: LLMRole | None = None
    ) -> ProviderResult[_Value]:
        with self._lock:
            self._calls.append(request)
            queue = self._queues.get(role)
            if not queue:
                raise ScriptedResponseError("No scripted response remains for this call.")
            response = queue.popleft()
        return response.resolve(request.request_id)
