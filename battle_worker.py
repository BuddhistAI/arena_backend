"""Battle generation: the queue and worker that generate a started Battle's
two outputs (translations or answers, by the Arena Challenge's type).

Starting a Battle stores it ``generating`` and puts a ``BattleTask`` on the
``BattleQueue`` that routes get from ``Depends(get_battle_queue)``, then
answers at once. A ``BattleWorker`` takes the task, runs both sides at the
same time through the model gateway (the Arena Prompt as the system message,
the input text as the user message, the Battle's saved generation settings; with
the skill's scripts to run where the Arena Challenge lets them, see
``service.script_tool``), and sets the
Battle ``ready`` with both outputs and usages, or ``failed`` with an error.
Nothing here depends on the HTTP request that started the Battle.

Provider-confirmed completed responses with no visible text are retained with
their actual usage and can be voted on. If one side fails or times out, the
other side's call is cancelled and the Battle fails.
``BattleWorker.sweep_stuck_battles`` fails Battles still generating more than
10 minutes (by the clock port) after they started, e.g. because a restart lost
their task.

In production ``start_battle_workers`` runs workers on daemon threads (only
when an inference provider is configured) plus a thread that sweeps at
startup and every minute (always). Tests hand the API a fresh
queue and call ``BattleWorker.drain``, which generates every queued Battle
on the calling thread, and call the sweep directly with a fake clock.
"""

import logging
import queue
import threading
import time
from service import configurations, funding
from models import Configuration
from dataclasses import replace
import uuid
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from datetime import timedelta
from typing import Any, Callable, Dict, List, Mapping, Optional

from sqlalchemy import select
from sqlalchemy.orm import Session

from models.battle import SIDES, Battle, BattleStatus, Side
from models.arena_challenge import ArenaChallenge
from ports.clock import Clock, utc_now
from service import arena_skills, human_generation, script_tool, translation
from ports.model_gateway import (
    Completion,
    GenerationSettings,
    ModelGateway,
    ModelGatewayCancelled,
    ModelGatewayError,
    ModelGatewayNoVisibleAnswer,
    ModelGatewayNotConfigured,
)
from ports.object_storage import ObjectStorage, get_object_storage
from ports.sandbox import Sandbox, SandboxError, get_sandbox

logger = logging.getLogger(__name__)

QUEUE_POLL_TIMEOUT_SECONDS = 5
STUCK_BATTLE_AFTER = timedelta(minutes=10)
"""A Battle still generating this long after it started is failed by the
sweep: its task was lost, e.g. to a server restart."""
SWEEP_INTERVAL_SECONDS = 60
STUCK_BATTLE_ERROR = (
    f"Still generating more than {STUCK_BATTLE_AFTER.total_seconds() / 60:g} minutes after it started "
    "(e.g. the server restarted)"
)


LOST_TRANSLATION_ERROR = "The translation of the outputs was lost (e.g. the server restarted)"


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
    latency_ms: int = 0
    cancelled: bool = False
    # The scripts it ran, as ``service.script_tool`` records them.
    script_runs: List[Dict[str, Any]] = field(default_factory=list)


@dataclass(frozen=True)
class _Request:
    """What both sides of a Battle are asked, read before any call is made."""

    prompt: str
    input_text: str
    # Whether the input is a question's English version: the models are then
    # told to answer in English, and their outputs are translated back.
    translated: bool
    models: Dict[Side, str]  # Arena Model ids
    settings: Dict[Side, GenerationSettings]
    # Where the skill's files are stored, if the models may run its scripts.
    snapshot_key: Optional[str] = None
    execution: dict = field(default_factory=dict)
    files: dict = field(default_factory=dict)
    instructions: dict = field(default_factory=dict)
    gateway: Optional[ModelGateway] = field(default=None, repr=False)
    # The price ceilings of a funded Battle's calls; empty otherwise.
    price_caps: dict = field(default_factory=dict)


@dataclass(frozen=True)
class _Scripts:
    """What both sides need to run the skill's scripts."""

    sandbox: Sandbox
    files: Mapping[str, bytes]


class BattleWorker:
    """Generates Battles from a ``BattleQueue``, one Battle at a time, both
    sides of it at once."""

    def __init__(
        self,
        *,
        battle_queue: BattleQueue,
        session_factory: Callable[[], Session],
        gateway: ModelGateway,
        clock: Clock = utc_now,
        worker_id: int = 1,
        translation_model: Optional[str] = None,
        storage: Callable[[], ObjectStorage] = get_object_storage,
        sandbox: Callable[[], Sandbox] = get_sandbox,
    ) -> None:
        self.battle_queue = battle_queue
        self.session_factory = session_factory
        self.gateway = gateway
        self.clock = clock
        self.worker_id = worker_id
        self.translation_model = translation_model or translation.translation_model()
        # Both only asked for by a Battle whose models may run scripts.
        self.storage = storage
        self.sandbox = sandbox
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

    def sweep_stuck_battles(self) -> int:
        """``sweep_stuck_battles`` with this worker's session factory and clock."""
        return sweep_stuck_battles(self.session_factory, self.clock)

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
            ready = self._finish(db, task.battle_id, request, sides)
            if ready and request.translated:
                # The Battle can be voted on already (in English); the
                # translated outputs appear when they are done.
                cost = translation.translate_outputs(
                    db, request.gateway or self.gateway, self.translation_model, task.battle_id, request.price_caps
                )
                funding.settle(db, db.get(Battle, task.battle_id), cost)
                db.commit()
        except Exception as exc:  # noqa: BLE001  one bad Battle must not stop the worker
            logger.exception("Battle worker %s: unexpected error on %s", self.worker_id, task.battle_id)
            db.rollback()
            self._fail(db, task.battle_id, f"Unexpected generation error: {exc}")
        finally:
            db.close()

    def _request(self, db: Session, battle_id: uuid.UUID) -> Optional[_Request]:
        battle = db.get(Battle, battle_id, with_for_update=True)
        if battle is None or battle.status is not BattleStatus.GENERATING:
            logger.info("Battle worker %s: Battle %s is not generating", self.worker_id, battle_id)
            return None
        arena_challenge = db.get(ArenaChallenge, battle.arena_challenge_id)
        translated = battle.source_text is not None
        funded = funding.claim(db, battle)
        if funded is False:
            return None
        gateway, caps = funded or (None, {})
        instructions = {}
        for side, info in (battle.execution or {}).items():
            record = db.get(Configuration, (battle.arena_challenge_id, info["configuration_id"]))
            custom = record.settings.get("custom_prompt") if record and record.settings else None
            if custom:
                instructions[side] = "\n\n" + custom
        return _Request(
            gateway=gateway, price_caps=caps, instructions=instructions,
            prompt=f"{arena_challenge.prompt}\n\n{translation.ANSWER_IN_ENGLISH}" if translated else arena_challenge.prompt,
            input_text=battle.input_text,
            translated=translated,
            models={side: info["model_id"] for side, info in battle.execution.items()} if battle.execution else {"a": battle.model_a, "b": battle.model_b},
            execution=battle.execution or {},
            files={side: configurations.resources(db, self.storage, info) for side, info in (battle.execution or {}).items()},
            # A funded Battle's price caps allow no per-request charges, so its
            # models do not search the web whatever its starter chose.
            settings={side: replace(human_generation.from_snapshot(battle.generation_settings, side), **caps,
                                    **({"web_search": False} if caps else {})) for side in SIDES},
            snapshot_key=arena_challenge.skill_source["snapshot_key"] if arena_challenge.scripts_enabled else None,
        )

    def _scripts(self, request: _Request) -> Optional[_Scripts]:
        """The skill's files from its snapshot (never from GitHub, so every
        Battle runs the same version) and the sandbox, or None if the models
        may not run scripts."""
        if request.snapshot_key is None:
            return None
        snapshot = self.storage().get_limited(request.snapshot_key, max_bytes=2 * arena_skills.MAX_SKILL_BYTES)
        return _Scripts(sandbox=self.sandbox(), files=arena_skills.read_snapshot(snapshot))

    def _generate(self, request: _Request) -> Dict[Side, _Side]:
        """Both sides at the same time, sharing one cancel event.

        Returns:
            Each side's outcome.
        """
        scripts = self._scripts(request)
        cancel = threading.Event()
        with ThreadPoolExecutor(max_workers=len(SIDES), thread_name_prefix="BattleSide") as pool:
            futures = {
                side: pool.submit(self._run_side, request, side, cancel, scripts) for side in SIDES
            }
            return {side: future.result() for side, future in futures.items()}

    def _run_side(
        self, request: _Request, side: Side, cancel: threading.Event, scripts: Optional[_Scripts]
    ) -> _Side:
        model_id = request.models[side]
        runs: List[Dict[str, Any]] = []
        try:
            started = time.monotonic()
            info = request.execution.get(side, {})
            own_scripts = info.get("harness") == configurations.SCRIPTS
            if info and not own_scripts and info["harness"] != configurations.DIRECT:
                from service.native_harness import run
                completion = run(info, request.files[side], request.prompt + request.instructions.get(side, ""), request.input_text, request.settings[side], cancel)
            elif scripts is None:
                system = request.prompt + request.instructions.get(side, "")
                message = configurations.user_message(request.files.get(side), request.input_text)
                if request.gateway and len(system.encode()) + len(message.encode()) + 1024 > funding.INPUT_LIMIT:
                    raise ModelGatewayError("Funded context limit exceeded.")
                if own_scripts:
                    completion = script_tool.answer(
                        request.gateway or self.gateway,
                        self.sandbox(),
                        request.files[side],
                        model_id,
                        system=system,
                        user=message,
                        settings=request.settings[side],
                        cancel=cancel,
                        runs=runs,
                        budget=script_tool.InputBudget(funding.INPUT_LIMIT) if request.gateway else None,
                    )
                else:
                    completion = (request.gateway or self.gateway).complete(
                        model_id,
                        system=system,
                        user=message,
                        settings=request.settings[side],
                        cancel=cancel,
                    )
            else:
                completion = script_tool.answer(
                    self.gateway,
                    scripts.sandbox,
                    scripts.files,
                    model_id,
                    system=request.prompt + request.instructions.get(side, ""),
                    user=request.input_text,
                    settings=request.settings[side],
                    cancel=cancel,
                    runs=runs,
                )
        except ModelGatewayNoVisibleAnswer as exc:
            # A provider-confirmed, billed empty response is a completed
            # outcome for human evaluation. Keep its exact text and usage;
            # do not cancel the other model or manufacture an answer.
            completion = exc.completion
        except ModelGatewayCancelled as exc:
            return _Side(error=f"{model_id}: {exc}", cancelled=True, script_runs=runs)
        except (ModelGatewayError, SandboxError) as exc:
            # Nobody can vote on this Battle now: stop paying for the other side.
            cancel.set()
            return _Side(error=f"{model_id}: {exc}", script_runs=runs)
        return _Side(completion=completion, script_runs=runs, latency_ms=round(1000 * (time.monotonic() - started)))

    def _finish(self, db: Session, battle_id: uuid.UUID, request: _Request, sides: Dict[Side, _Side]) -> bool:
        """Record both sides; returns whether the Battle is now ready."""
        battle = db.get(Battle, battle_id, with_for_update=True)
        if battle is None or battle.status is not BattleStatus.GENERATING:
            # E.g. the stuck-Battle sweep failed it meanwhile; keep that.
            db.rollback()
            return False
        if battle.execution:
            battle.execution = {side: dict(battle.execution[side], latency_ms=outcome.latency_ms,
                **({"script_calls": len(outcome.script_runs)} if battle.execution[side]["harness"] == configurations.SCRIPTS else {}),
                status="failed" if outcome.error else "completed") for side, outcome in sides.items()}
        for side, outcome in sides.items():
            if outcome.completion is not None:
                battle.record_side(side, outcome.completion.output, outcome.completion.usage,
                                   outcome.completion.citations)
        if request.snapshot_key is not None or any(
            info["harness"] == configurations.SCRIPTS for info in request.execution.values()
        ):
            battle.script_runs = {side: outcome.script_runs for side, outcome in sides.items()}
        failed = [side for side in SIDES if sides[side].error]
        # A side cancelled because the other failed is not the reason.
        reasons = [side for side in failed if not sides[side].cancelled] or failed
        errors = [f"Model {side.upper()} ({sides[side].error})" for side in reasons]
        if errors:
            if battle.execution:
                battle.execution = {side: dict(info, status="failed") if info["status"] == "generating" else info
                                    for side, info in battle.execution.items()}
            battle.status = BattleStatus.FAILED
            battle.error_message = "; ".join(errors)
        else:
            battle.status = BattleStatus.READY
        # A Battle whose answers are translated next is settled after that.
        if errors or not request.translated:
            funding.settle(db, battle)
        db.commit()
        logger.info("Battle worker %s: Battle %s is %s", self.worker_id, battle_id, battle.status.value)
        return battle.status is BattleStatus.READY

    def _fail(self, db: Session, battle_id: uuid.UUID, error: str) -> None:
        """Mark the Battle failed with ``error``, unless it already left
        ``generating``."""
        battle = db.get(Battle, battle_id, with_for_update=True)
        if battle is not None and battle.status is BattleStatus.GENERATING:
            if battle.execution:
                battle.execution = {side: dict(info, status="failed") if info["status"] == "generating" else info
                                    for side, info in battle.execution.items()}
            battle.status = BattleStatus.FAILED
            battle.error_message = error
            funding.settle(db, battle)
        db.commit()


def sweep_stuck_battles(session_factory: Callable[[], Session], clock: Clock = utc_now) -> int:
    """Fail every Battle that has been generating for more than
    ``STUCK_BATTLE_AFTER`` by ``clock``. A Battle a worker is finishing
    right now (its row locked) is skipped; the next sweep sees it. Needs no
    model gateway, so it runs even with no inference provider configured.

    Returns:
        How many Battles were failed.
    """
    cutoff = clock() - STUCK_BATTLE_AFTER
    db = session_factory()
    try:
        stuck = db.scalars(
            select(Battle)
            .where(Battle.status == BattleStatus.GENERATING, Battle.created_at < cutoff)
            .with_for_update(skip_locked=True)
        ).all()
        for battle in stuck:
            if battle.execution:
                battle.execution = {side: dict(info, status="failed") if info["status"] == "generating" else info
                                    for side, info in battle.execution.items()}
            battle.status = BattleStatus.FAILED
            battle.error_message = STUCK_BATTLE_ERROR
            funding.settle(db, battle)
        # Outputs whose translation was lost (e.g. to a restart) stop being
        # shown as "translating".
        lost = db.scalars(
            select(Battle)
            .where(
                Battle.source_text.isnot(None),
                Battle.output_a.isnot(None),
                Battle.output_b.isnot(None),
                Battle.output_a_translated.is_(None),
                Battle.output_translation_error.is_(None),
                Battle.status != BattleStatus.FAILED,
                Battle.created_at < cutoff,
            )
            .with_for_update(skip_locked=True)
        ).all()
        for battle in lost:
            battle.output_translation_error = LOST_TRANSLATION_ERROR
            funding.settle(db, battle, None)  # nobody knows what was billed
        db.commit()
    finally:
        db.close()
    if stuck:
        logger.warning("Battle sweep failed %s stuck Battles", len(stuck))
    return len(stuck)


battle_queue = BattleQueue()
_workers: List[BattleWorker] = []
_worker_threads: List[threading.Thread] = []
_stop_sweeping = threading.Event()


def get_battle_queue() -> BattleQueue:
    """FastAPI dependency for the queue that started Battles go on.

    Returns:
        The process-wide queue the worker threads read.
    """
    return battle_queue


def start_battle_workers(num_workers: int = 2) -> None:
    """Start the stuck-Battle sweep and worker threads that generate
    Battles. With no inference provider configured only the sweep starts
    (and the log says why): Battle starts then answer 503, so nothing is
    queued, but Battles left generating by an earlier run are still failed.

    Args:
        num_workers: How many Battles may generate at once.

    Raises:
        ProviderConfigError: ``ARENA_MODEL_PROVIDERS`` is malformed; nothing
            starts, and neither does the server.
    """
    import database
    from ports.model_gateway import get_model_gateway

    try:
        gateway = get_model_gateway()
    except ModelGatewayNotConfigured as exc:
        gateway = None
        logger.warning("Battle workers not started: %s", exc)
    _start_sweeping(lambda: sweep_stuck_battles(database.SessionLocal))
    if gateway is None:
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


def _start_sweeping(sweep: Callable[[], int], interval_seconds: float = SWEEP_INTERVAL_SECONDS) -> None:
    """Run ``sweep`` at startup and then every ``interval_seconds`` on a
    daemon thread, so Battles whose task was lost in a restart are failed."""

    def loop() -> None:
        while not _stop_sweeping.is_set():
            try:
                sweep()
            except Exception:
                logger.exception("Battle sweep failed")
            _stop_sweeping.wait(interval_seconds)

    _stop_sweeping.clear()
    thread = threading.Thread(target=loop, daemon=True, name="BattleSweep")
    _worker_threads.append(thread)
    thread.start()


def stop_battle_workers() -> None:
    """Stop every Battle worker and the sweep."""
    _stop_sweeping.set()
    for worker in _workers:
        battle_queue.tasks.put(None)
        worker.stop()
    for thread in _worker_threads:
        thread.join(timeout=10)
    _workers.clear()
    _worker_threads.clear()
