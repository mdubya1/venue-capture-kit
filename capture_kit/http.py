"""REST fetching with a retry ladder that catches what actually gets raised.

Standard library only.

Why the ladder is shaped this way: venue APIs fail on more layers than the
obvious one, and each layer raises a different exception family.

- DNS and connect failures surface as ``urllib.error.URLError``.
- HTTP status errors surface as ``urllib.error.HTTPError``.
- A read timeout on an already-open socket raises ``TimeoutError`` from the
  ``read()`` call itself. It never passes through urllib's wrapper.
- A peer that closes mid-body raises ``http.client.HTTPException``
  subclasses such as ``IncompleteRead``, or a bare ``ConnectionResetError``.

A handler that only catches ``URLError`` looks correct in review, passes a
happy-path test, and still loses data in production the first time a read
stalls. So the ladder catches ``TimeoutError``, ``OSError``, and
``HTTPException`` as siblings of the urllib errors, and the test suite pins
the attempt count for every one of those failure shapes.

Status handling is deliberate too:

- 429 and 5xx are retried with exponential backoff plus jitter; a 429 with a
  ``Retry-After`` header waits at least that long (capped).
- Any other 4xx fails fast on the first attempt. Retrying a 401 or a 404 at
  a venue just burns your rate limit and hides a config error.
"""

from __future__ import annotations

import http.client
import json
import random
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, field


DEFAULT_RETRY_STATUSES = (429, 500, 502, 503, 504)


@dataclass(frozen=True)
class RetryPolicy:
    """How many times to try and how long to wait between tries."""

    attempts: int = 4
    base_delay: float = 0.5
    max_delay: float = 8.0
    jitter: float = 0.25  # fraction of the delay added as random spread
    retry_statuses: tuple[int, ...] = DEFAULT_RETRY_STATUSES

    def delay_for(self, attempt: int, rng: random.Random | None = None) -> float:
        """Backoff before the given attempt number (attempt 1 is the first retry)."""
        base = min(self.max_delay, self.base_delay * (2 ** (attempt - 1)))
        if self.jitter <= 0:
            return base
        rng = rng or random
        return base * (1.0 + rng.uniform(0.0, self.jitter))


@dataclass
class FetchResult:
    """Outcome of one logical fetch, however many attempts it took."""

    url: str
    ok: bool
    status: int | None
    body: bytes | None
    attempts: int
    elapsed: float
    error: str | None = None
    headers: dict = field(default_factory=dict)

    def json(self):
        if self.body is None:
            raise ValueError("no body to decode")
        return json.loads(self.body.decode("utf-8"))


class RestClient:
    """A small blocking REST client with the retry ladder built in.

    ``urlopen_fn`` and ``sleep_fn`` are injectable so tests can drive every
    failure shape deterministically and assert the exact attempt count.
    """

    def __init__(
        self,
        user_agent: str = "venue-capture-kit/0.1",
        timeout: float = 10.0,
        policy: RetryPolicy | None = None,
        urlopen_fn=None,
        sleep_fn=None,
        rng: random.Random | None = None,
    ):
        self.user_agent = user_agent
        self.timeout = timeout
        self.policy = policy or RetryPolicy()
        self._urlopen = urlopen_fn or urllib.request.urlopen
        self._sleep = sleep_fn or time.sleep
        self._rng = rng

    def get(self, url: str, headers: dict | None = None) -> FetchResult:
        policy = self.policy
        req_headers = {"User-Agent": self.user_agent, "Accept": "application/json"}
        if headers:
            req_headers.update(headers)

        started = time.monotonic()
        attempts = 0
        last_error: str | None = None
        last_status: int | None = None

        while attempts < policy.attempts:
            attempts += 1
            request = urllib.request.Request(url, headers=req_headers)
            try:
                with self._urlopen(request, timeout=self.timeout) as resp:
                    body = resp.read()
                    status = getattr(resp, "status", 200)
                    return FetchResult(
                        url=url,
                        ok=True,
                        status=status,
                        body=body,
                        attempts=attempts,
                        elapsed=time.monotonic() - started,
                        headers=dict(getattr(resp, "headers", {}) or {}),
                    )
            except urllib.error.HTTPError as exc:
                last_status = exc.code
                last_error = f"HTTP {exc.code}"
                if exc.code not in policy.retry_statuses:
                    # Fail fast: a non-retryable 4xx is a caller bug or an
                    # auth/config problem, not a transient venue hiccup.
                    break
                if attempts >= policy.attempts:
                    break
                delay = policy.delay_for(attempts, self._rng)
                retry_after = _retry_after_seconds(exc)
                if retry_after is not None:
                    delay = min(max(delay, retry_after), policy.max_delay)
                self._sleep(delay)
            except (TimeoutError, OSError, http.client.HTTPException) as exc:
                # The sibling catches. TimeoutError covers the mid-read stall,
                # OSError covers URLError plus reset/refused sockets, and
                # HTTPException covers IncompleteRead and friends. Dropping any
                # one of these reintroduces a silent-loss mode.
                last_error = f"{type(exc).__name__}: {exc}"
                last_status = None
                if attempts >= policy.attempts:
                    break
                self._sleep(policy.delay_for(attempts, self._rng))

        return FetchResult(
            url=url,
            ok=False,
            status=last_status,
            body=None,
            attempts=attempts,
            elapsed=time.monotonic() - started,
            error=last_error,
        )


def _retry_after_seconds(exc: urllib.error.HTTPError) -> float | None:
    """Parse a numeric Retry-After header if one is present."""
    try:
        value = exc.headers.get("Retry-After") if exc.headers else None
    except AttributeError:
        return None
    if value is None:
        return None
    try:
        seconds = float(value)
    except (TypeError, ValueError):
        return None  # HTTP-date form: rare on venue APIs, skip rather than parse
    return max(0.0, seconds)
