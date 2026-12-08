"""Battle generation: the queue and worker that translate a started Battle.

Starting a Battle stores it ``generating`` and puts a ``BattleTask`` on the
``BattleQueue`` that routes get from ``Depends(get_battle_queue)``, then
answers at once. A ``BattleWorker`` takes the task, runs both sides at the
same time through the model gateway (the Arena Prompt as the system message,
the input text as the user message, ``GENERATION_SETTINGS``), and sets the
Battle ``ready`` with both outputs and usages, or ``failed`` with an error.
Nothing here depends on the HTTP request that started the Battle.

In production ``start_battle_workers`` runs workers on daemon threads. Tests
hand the API a fresh queue and call ``BattleWorker.drain``, which generates
every queued Battle on the calling thread.
"""

import logging
import queue
import threading
import uuid
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from typing import Callable, List, Optional

from sqlalchemy.orm import Session

from models.battle import Battle, BattleStatus
from models.zero_shot_arena_challenge import ZeroShotArenaChallenge
from ports.model_gateway import (
    GENERATION_SETTINGS,
    Completion,
    ModelGateway,
    ModelGatewayCancelled,
    ModelGatewayError,
    ModelGatewayNotConfigured,
)

logger = logging.getLogger(__name__)

QUEUE_POLL_TIMEOUT_SECONDS = 5
SIDES = ("a", "b")


@dataclass
class BattleTask:
    """A stored Battle waiting to be generated."""

    battle_id: uuid.UUID


class BattleQueue:
    """The Battles waiting for a worker."""

    def __init__(self) -> None:
        self.tasks: "queue.Queue[Optional[BattleTask]]" = queue.Queue()

    def add_task(self, task: BattleTask) -> None:
        self.tasks.put(task)
        logger.info("Battle queued: %s (queue size: %s)", task.battle_id, self.tasks.qsize())


@dataclass(frozen=True)
class _Side:
    """What one side's call came back with: a completion, or why it failed."""

    completion: Optional[Completion] = None
    error: Optional[str] = None
    cancelled: bool = False


@dataclass(frozen=True)
class _Request:
    """What both sides of a Battle are asked, read before any call is made."""

    prompt: str
    input_text: str
    models: dict  # side -> Arena Model id


class BattleWorker:
    """Generates Battles from a ``BattleQueue``, one Battle at a time, both
    sides of it at once."""

    def __init__(
        self,
        *,
        battle_queue: BattleQueue,
        session_factory: Callable[[], Session],
        gateway: ModelGateway,
        worker_id: int = 1,
    ) -> None:
        self.battle_queue = battle_queue
        self.session_factory = session_factory
        self.gateway = gateway
        self.worker_id = worker_id
        self.is_running = False

    def drain(self) -> int:
        """Generate queued Battles on the calling thread until none is left.

        Returns:
            How many Battles were processed.
        """
        processed = 0
        while True:
            try:
                task = self.battle_queue.tasks.get_nowait()
            except queue.Empty:
                return processed
            self._process_and_mark(task)
            processed += 1

    def run(self) -> None:
        """The worker thread's loop; stops on a ``None`` task."""
        self.is_running = True
        logger.info("Battle worker %s started", self.worker_id)
        while self.is_running:
            try:
                task = self.battle_queue.tasks.get(timeout=QUEUE_POLL_TIMEOUT_SECONDS)
            except queue.Empty:
                continue
            if task is None:
                self.battle_queue.tasks.task_done()
                break
            self._process_and_mark(task)
        logger.info("Battle worker %s stopped", self.worker_id)

    def stop(self) -> None:
        self.is_running = False

    def _process_and_mark(self, task: BattleTask) -> None:
        try:
            self.process_battle(task)
        finally:
            self.battle_queue.tasks.task_done()

    def process_battle(self, task: BattleTask) -> None:
        """Generate one Battle and record the outcome on it. Never raises:
        whatever goes wrong fails that Battle, and the worker goes on."""
        db = self.session_factory()
        try:
            request = self._request(db, task.battle_id)
            if request is None:
                return
            # The transaction is not held open while the models answer.
            db.commit()
            sides = self._generate(request)
            self._finish(db, task.battle_id, request, sides)
        except Exception as exc:  # noqa: BLE001  one bad Battle must not stop the worker
            logger.exception("Battle worker %s: unexpected error on %s", self.worker_id, task.battle_id)
            db.rollback()
            self._fail(db, task.battle_id, f"Unexpected generation error: {exc}")
        finally:
            db.close()

    def _request(self, db: Session, battle_id: uuid.UUID) -> Optional[_Request]:
        battle = db.get(Battle, battle_id)
        if battle is None or battle.status is not BattleStatus.GENERATING:
            logger.info("Battle worker %s: Battle %s is not generating", self.worker_id, battle_id)
            return None
        challenge = db.get(ZeroShotArenaChallenge, battle.arena_challenge_id)
        return _Request(
            prompt=challenge.prompt,
            input_text=battle.input_text,
            models={"a": battle.model_a, "b": battle.model_b},
        )

    def _generate(self, request: _Request) -> dict:
        """Both sides at the same time, sharing one cancel event.

        Returns:
            side -> ``_Side``.
        """
        cancel = threading.Event()
        with ThreadPoolExecutor(max_workers=len(SIDES), thread_name_prefix="BattleSide") as pool:
            futures = {
                side: pool.submit(self._run_side, request, request.models[side], cancel) for side in SIDES
            }
            return {side: future.result() for side, future in futures.items()}

    def _run_side(self, request: _Request, model_id: str, cancel: threading.Event) -> _Side:
        try:
            completion = self.gateway.complete(
                model_id,
                system=request.prompt,
                user=request.input_text,
                settings=GENERATION_SETTINGS,
                cancel=cancel,
            )
        except ModelGatewayCancelled as exc:
            return _Side(error=f"{model_id}: {exc}", cancelled=True)
        except ModelGatewayError as exc:
            # Nobody can vote on this Battle now: stop paying for the other side.
            cancel.set()
            return _Side(error=f"{model_id}: {exc}")
        return _Side(completion=completion)

    def _finish(self, db: Session, battle_id: uuid.UUID, request: _Request, sides: dict) -> None:
        battle = db.get(Battle, battle_id, with_for_update=True)
        if battle is None or battle.status is not BattleStatus.GENERATING:
            # E.g. the stuck-Battle sweep failed it meanwhile; keep that.
            db.rollback()
            return
        for side, outcome in sides.items():
            if outcome.completion is not None:
                battle.record_side(side, outcome.completion.output, outcome.completion.usage)
        failed = [side for side in SIDES if sides[side].error]
        # A side cancelled because the other failed is not the reason.
        reasons = [side for side in failed if not sides[side].cancelled] or failed
        errors = [f"Model {side.upper()} ({sides[side].error})" for side in reasons]
        if errors:
            battle.status = BattleStatus.FAILED
            battle.error_message = "; ".join(errors)
        else:
            battle.status = BattleStatus.READY
        db.commit()
        logger.info("Battle worker %s: Battle %s is %s", self.worker_id, battle_id, battle.status.value)

    def _fail(self, db: Session, battle_id: uuid.UUID, error: str) -> None:
        """Mark the Battle failed with ``error``, unless it already left
        ``generating``."""
        battle = db.get(Battle, battle_id, with_for_update=True)
        if battle is not None and battle.status is BattleStatus.GENERATING:
            battle.status = BattleStatus.FAILED
            battle.error_message = error
        db.commit()


battle_queue = BattleQueue()
_workers: List[BattleWorker] = []
_worker_threads: List[threading.Thread] = []


def get_battle_queue() -> BattleQueue:
    """FastAPI dependency for the queue that started Battles go on.

    Returns:
        The process-wide queue the worker threads read.
    """
    return battle_queue


def start_battle_workers(num_workers: int = 2) -> None:
    """Start worker threads that generate Battles. Does nothing (and logs
    why) when ``OPENROUTER_API_KEY`` is not set; Battle starts then answer
    503, so nothing is queued.

    Args:
        num_workers: How many Battles may generate at once.
    """
    import database
    from ports.model_gateway import get_model_gateway

    try:
        gateway = get_model_gateway()
    except ModelGatewayNotConfigured as exc:
        logger.warning("Battle workers not started: %s", exc)
        return
    for i in range(num_workers):
        worker = BattleWorker(
            battle_queue=battle_queue, session_factory=database.SessionLocal, gateway=gateway, worker_id=i + 1
        )
        thread = threading.Thread(target=worker.run, daemon=True, name=f"BattleWorker-{i + 1}")
        _workers.append(worker)
        _worker_threads.append(thread)
        thread.start()
    logger.info("Started %s Battle workers", num_workers)


def stop_battle_workers() -> None:
    """Stop every Battle worker."""
    for worker in _workers:
        battle_queue.tasks.put(None)
        worker.stop()
    for thread in _worker_threads:
        thread.join(timeout=10)
