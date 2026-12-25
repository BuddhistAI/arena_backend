"""The discovery/Studio layer. Existing battle and scoring tables remain authoritative.

Dataset versions and AI comparisons are immutable evidence. Human ratings never
receive an AI vote. Money on a pledge is an intention, never an available balance.
"""
import datetime
import uuid

from sqlalchemy import (Boolean, CheckConstraint, Column, DateTime, ForeignKey,
                        Index, Integer, JSON, Numeric, String, Text, UniqueConstraint, text)
from sqlalchemy.dialects.postgresql import UUID
from database import Base


def now():
    return datetime.datetime.now(datetime.timezone.utc).replace(tzinfo=None)


class Paper(Base):
    """An exam paper: questions, with or without the correct answers.

    It knows nothing about AIs or grading. A test (``Evaluation``) copies its
    questions, so changing or deleting a paper never changes a test.
    ``cases`` has the shape of ``DatasetVersion.cases``; ``reference`` is the
    correct answer, which only the owner and administrators may read. A
    deleted paper keeps its row (tests name it) but no questions or files.
    """
    __tablename__ = "platform_paper"
    __table_args__ = (
        CheckConstraint("kind IN ('written','translations','letters','pages','recordings','other')", name="ck_platform_paper_kind"),
        CheckConstraint("access IN ('private','public')", name="ck_platform_paper_access"),
        CheckConstraint("status IN ('active','deleted')", name="ck_platform_paper_status"),
    )
    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    owner_id = Column(String, ForeignKey("user.id"), nullable=False, index=True)
    name = Column(String(180), nullable=False)
    description = Column(Text, nullable=False, default="")
    kind = Column(String(20), nullable=False)
    task = Column(String(80), nullable=False)
    input_language = Column(String(40), nullable=False)
    output_language = Column(String(40), nullable=False)
    access = Column(String(16), nullable=False, default="private")
    # Needed to share it with everyone: the credit, the license and the
    # owner's word that they may share it.
    maker = Column(String(200), nullable=True)
    license = Column(String(200), nullable=True)
    rights_confirmed = Column(Boolean, nullable=False, default=False)
    version = Column(Integer, nullable=False, default=1)
    cases = Column(JSON, nullable=False, default=list)
    # What lists and rules need to know about the cases without loading them
    # (``service.papers.facts``), written together with them.
    facts = Column(JSON, nullable=False, default=dict)
    # How the correct texts are written: numbers, abbreviations and so on.
    writing_rules = Column(Text, nullable=False, default="", server_default="")
    # The paper with the open questions, for one of multiple choice made from it.
    made_from = Column(UUID(as_uuid=True), ForeignKey("platform_paper.id"), nullable=True, index=True)
    # A private zip with the images or recordings the cases name in "media".
    media_key = Column(Text, nullable=True)
    status = Column(String(16), nullable=False, default="active")
    created_at = Column(DateTime, nullable=False, default=now)
    updated_at = Column(DateTime, nullable=False, default=now, onupdate=now)


class DraftRun(Base):
    """AIs writing first drafts of the texts of a paper's recordings or page
    images (``service.drafts``). Like ``AiRun``, it keeps its row as the
    record of what was spent, also when the paper is deleted."""
    __tablename__ = "platform_draft_run"
    __table_args__ = (
        CheckConstraint("status IN ('queued','running','completed','failed','cancelled','budget_exhausted')", name="ck_platform_draft_run_status"),
        CheckConstraint("source IN ('personal','platform')", name="ck_platform_draft_run_source"),
    )
    id = Column(UUID(as_uuid=True), primary_key=True)
    paper_id = Column(UUID(as_uuid=True), ForeignKey("platform_paper.id"), nullable=False, index=True)
    created_by = Column(String, ForeignKey("user.id"), nullable=False, index=True)
    # Whose OpenRouter key pays. A personal key is pinned to its version.
    source = Column(String(16), nullable=False)
    key_version = Column(String, nullable=True)
    # "drafts" (``Draft`` rows) or a purpose of ``service.tasks`` (``PaperTask`` rows).
    purpose = Column(String(16), nullable=False, default="drafts", server_default="drafts")
    # The name and price of each model by its id, as they were when the run started.
    models = Column(JSON, nullable=False)
    status = Column(String(20), nullable=False, default="queued", index=True)
    cancel_requested = Column(Boolean, nullable=False, default=False)
    budget_usd = Column(Numeric(18, 8), nullable=False)
    spent_usd = Column(Numeric(18, 8), nullable=False, default=0)
    # The most that calls with an unknown outcome can have cost.
    unknown_usd = Column(Numeric(18, 8), nullable=False, default=0)
    created_at = Column(DateTime, nullable=False, default=now)
    updated_at = Column(DateTime, nullable=False, default=now)
    completed_at = Column(DateTime, nullable=True)

    @property
    def cost_complete(self):
        return not self.unknown_usd


class Draft(Base):
    """One AI's text of one recording or page image. Never a correct text."""
    __tablename__ = "platform_draft"
    __table_args__ = (
        UniqueConstraint("paper_id", "media", "writer", name="uq_platform_draft"),
        CheckConstraint("status IN ('waiting','running','done','failed')", name="ck_platform_draft_status"),
    )
    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    paper_id = Column(UUID(as_uuid=True), ForeignKey("platform_paper.id"), nullable=False, index=True)
    # None for a text that was sent in as a file.
    run_id = Column(UUID(as_uuid=True), ForeignKey("platform_draft_run.id"), nullable=True, index=True)
    media = Column(Text, nullable=False)
    # The model's id, or "file:" and the name its texts were sent in under.
    # Never shown next to a text: the name must not influence who corrects it.
    writer = Column(String(200), nullable=False)
    status = Column(String(16), nullable=False)
    output = Column(Text, nullable=True)
    # A word that the page puts into a sentence (``service.drafts.PROBLEMS``).
    problem = Column(String(40), nullable=True)
    most_usd = Column(Numeric(18, 8), nullable=False, default=0)
    cost_usd = Column(Numeric(18, 8), nullable=True)
    updated_at = Column(DateTime, nullable=False, default=now)


class PaperTask(Base):
    """One other call to an AI for a paper (``service.tasks``), with exactly
    what was sent and what came back."""
    __tablename__ = "platform_paper_task"
    __table_args__ = (
        CheckConstraint("status IN ('waiting','running','done','failed')", name="ck_platform_paper_task_status"),
    )
    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    paper_id = Column(UUID(as_uuid=True), ForeignKey("platform_paper.id"), nullable=False, index=True)
    run_id = Column(UUID(as_uuid=True), ForeignKey("platform_draft_run.id"), nullable=False, index=True)
    # What the call is about, for example the id of a question.
    subject = Column(Text, nullable=False)
    writer = Column(String(200), nullable=False)
    system = Column(Text, nullable=False)
    prompt = Column(Text, nullable=False)
    status = Column(String(16), nullable=False)
    output = Column(Text, nullable=True)
    problem = Column(String(40), nullable=True)
    most_usd = Column(Numeric(18, 8), nullable=False, default=0)
    cost_usd = Column(Numeric(18, 8), nullable=True)
    updated_at = Column(DateTime, nullable=False, default=now)


class KeyAnswer(Base):
    """A correct answer to a question, proposed or confirmed by a person
    (``service.answer_key``). A question can have several, one for each
    tradition. Only confirmed ones ever go into the paper."""
    __tablename__ = "platform_key_answer"
    __table_args__ = (
        UniqueConstraint("paper_id", "question", "tradition", name="uq_platform_key_answer"),
        CheckConstraint("status IN ('proposed','confirmed')", name="ck_platform_key_answer_status"),
    )
    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    paper_id = Column(UUID(as_uuid=True), ForeignKey("platform_paper.id"), nullable=False, index=True)
    question = Column(Text, nullable=False)
    # Empty when the answer holds for everybody.
    tradition = Column(String(120), nullable=False, default="")
    text = Column(Text, nullable=False)
    # What a grader needs: {"must", "wrong", "sources"}, each a list of texts.
    guide = Column(JSON, nullable=False)
    # The AI's answer it began with, and what an AI changed in it:
    # {"before", "after", "note"}, the note being the expert's that caused it.
    draft_id = Column(UUID(as_uuid=True), ForeignKey("platform_draft.id"), nullable=True)
    changes = Column(JSON, nullable=False, default=list)
    status = Column(String(16), nullable=False)
    confirmed_by = Column(String, ForeignKey("user.id"), nullable=True)
    confirmed_at = Column(DateTime, nullable=True)
    revision = Column(Integer, nullable=False, default=1)
    created_at = Column(DateTime, nullable=False, default=now)


class ChoiceQuestion(Base):
    """A multiple-choice question about one point of an open question,
    proposed by an AI or confirmed by a person (``service.choices``)."""
    __tablename__ = "platform_choice_question"
    __table_args__ = (
        CheckConstraint("status IN ('proposed','confirmed')", name="ck_platform_choice_question_status"),
    )
    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    paper_id = Column(UUID(as_uuid=True), ForeignKey("platform_paper.id"), nullable=False, index=True)
    # The id of the open question in the paper.
    question = Column(Text, nullable=False)
    point = Column(Text, nullable=False)
    text = Column(Text, nullable=False)
    # {"id", "text", "correct", "draft", "said"}: "draft" is the wrong answer
    # that a wrong choice comes from, "said" its exact words there.
    choices = Column(JSON, nullable=False)
    # {"asked", "right"}: how often AIs found the right choice without the question.
    giveaway = Column(JSON(none_as_null=True), nullable=True)
    status = Column(String(16), nullable=False)
    confirmed_by = Column(String, ForeignKey("user.id"), nullable=True)
    confirmed_at = Column(DateTime, nullable=True)
    revision = Column(Integer, nullable=False, default=1)
    created_at = Column(DateTime, nullable=False, default=now)


class AiJudge(Base):
    """An AI that grades the answers of a paper (``service.answer_judge``).
    The newest one of a paper counts. It is used only after its owner saw how
    well it agrees with people."""
    __tablename__ = "platform_ai_judge"
    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    paper_id = Column(UUID(as_uuid=True), ForeignKey("platform_paper.id"), nullable=False, index=True)
    model_id = Column(String(200), nullable=False)
    name = Column(String(200), nullable=False)
    # Whether it gets the correct answers.
    with_key = Column(Boolean, nullable=False, default=False)
    # The version of the paper, with its help for grading, that it was tried on.
    version = Column(Integer, nullable=False)
    created_by = Column(String, ForeignKey("user.id"), nullable=False)
    created_at = Column(DateTime, nullable=False, default=now)
    used_by = Column(String, ForeignKey("user.id"), nullable=True)
    used_at = Column(DateTime, nullable=True)
    # The agreement the owner saw when they turned it on.
    agreement = Column(JSON(none_as_null=True), nullable=True)


class JudgeGrade(Base):
    """What an AI judge thinks of one answer. Never mixed with ``AnswerGrade``."""
    __tablename__ = "platform_judge_grade"
    __table_args__ = (
        UniqueConstraint("judge_id", "draft_id", name="uq_platform_judge_grade"),
        CheckConstraint("score BETWEEN 0 AND 100", name="ck_platform_judge_grade_score"),
        CheckConstraint("verdict IN ('correct','partly','wrong')", name="ck_platform_judge_grade_verdict"),
    )
    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    judge_id = Column(UUID(as_uuid=True), ForeignKey("platform_ai_judge.id"), nullable=False)
    paper_id = Column(UUID(as_uuid=True), ForeignKey("platform_paper.id"), nullable=False, index=True)
    draft_id = Column(UUID(as_uuid=True), ForeignKey("platform_draft.id"), nullable=False)
    score = Column(Integer, nullable=False)
    verdict = Column(String(16), nullable=False)
    reason = Column(Text, nullable=False, default="")
    created_at = Column(DateTime, nullable=False, default=now)


class PaperText(Base):
    """What a person made of one recording or page image: the text, and the
    draft it began with. It becomes a correct text only when the owner puts
    it into the paper (``service.corrections.publish``)."""
    __tablename__ = "platform_paper_text"
    __table_args__ = (
        UniqueConstraint("paper_id", "media", name="uq_platform_paper_text"),
        CheckConstraint("status IN ('started','done','unclear')", name="ck_platform_paper_text_status"),
        CheckConstraint("check_status IN ('agreed','differs','settled')", name="ck_platform_paper_text_check"),
    )
    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    paper_id = Column(UUID(as_uuid=True), ForeignKey("platform_paper.id"), nullable=False, index=True)
    media = Column(Text, nullable=False)
    text = Column(Text, nullable=False, default="")
    status = Column(String(16), nullable=False)
    # The draft it began with and which AI wrote it (``Draft.writer``); both
    # None for a text that was written without a draft.
    writer = Column(String(200), nullable=True)
    draft = Column(Text, nullable=True)
    corrected_by = Column(String, ForeignKey("user.id"), nullable=False)
    updated_at = Column(DateTime, nullable=False, default=now)
    # Counts every change, so that an older open page cannot overwrite a newer one.
    revision = Column(Integer, nullable=False, default=1)
    # The version of the paper that has it; None while the paper does not.
    paper_version = Column(Integer, nullable=True)
    # The second person's text; None with a check_status means "cannot be understood".
    check_status = Column(String(16), nullable=True)
    check_text = Column(Text, nullable=True)
    checked_by = Column(String, ForeignKey("user.id"), nullable=True)
    checked_at = Column(DateTime, nullable=True)


class AnswerGrade(Base):
    """What one person thinks of one AI's answer (``service.grades``). It
    counts once it has a score and a verdict; before that it is being written."""
    __tablename__ = "platform_answer_grade"
    __table_args__ = (
        UniqueConstraint("draft_id", "user_id", name="uq_platform_answer_grade"),
        CheckConstraint("score BETWEEN 0 AND 100", name="ck_platform_answer_grade_score"),
        CheckConstraint("verdict IN ('correct','partly','wrong')", name="ck_platform_answer_grade_verdict"),
    )
    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    paper_id = Column(UUID(as_uuid=True), ForeignKey("platform_paper.id"), nullable=False, index=True)
    draft_id = Column(UUID(as_uuid=True), ForeignKey("platform_draft.id"), nullable=False)
    user_id = Column(String, ForeignKey("user.id"), nullable=False)
    score = Column(Integer, nullable=True)
    verdict = Column(String(16), nullable=True)
    note = Column(Text, nullable=False, default="")
    # Notes on selected words: {"start", "end", "quote", "note"}, with offsets
    # in Unicode characters of the answer.
    marks = Column(JSON, nullable=False, default=list)
    # Counts every change, so that an older open page cannot overwrite a newer one.
    revision = Column(Integer, nullable=False, default=1)
    updated_at = Column(DateTime, nullable=False, default=now)

    @property
    def complete(self):
        return self.score is not None and self.verdict is not None


class PaperChecker(Base):
    """A second person who may see the files and finished texts of a paper,
    or an expert who may grade the answers to its questions."""
    __tablename__ = "platform_paper_checker"
    paper_id = Column(UUID(as_uuid=True), ForeignKey("platform_paper.id"), primary_key=True)
    user_id = Column(String, ForeignKey("user.id"), primary_key=True)
    added_by = Column(String, ForeignKey("user.id"), nullable=False)
    created_at = Column(DateTime, nullable=False, default=now)


class PaperVersion(Base):
    """The questions of an exam paper at one version, for its owner. Written
    when the questions are first replaced, for the old and the new version, so
    a paper that never changed has none. Its image or recording files are not
    kept. Deleted with the paper."""
    __tablename__ = "platform_paper_version"
    __table_args__ = (UniqueConstraint("paper_id", "version", name="uq_platform_paper_version"),)
    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    paper_id = Column(UUID(as_uuid=True), ForeignKey("platform_paper.id"), nullable=False)
    version = Column(Integer, nullable=False)
    cases = Column(JSON, nullable=False)
    facts = Column(JSON, nullable=False)
    # What changed, in the owner's words.
    note = Column(String(500), nullable=False, default="")
    created_at = Column(DateTime, nullable=False, default=now)


class Evaluation(Base):
    __tablename__ = "platform_evaluation"
    __table_args__ = (
        CheckConstraint("participant_access IN ('public','team')", name="ck_platform_participants"),
        CheckConstraint("result_visibility IN ('public','team')", name="ck_platform_visibility"),
        CheckConstraint("status IN ('draft','published','archived')", name="ck_platform_status"),
        CheckConstraint("reference_mode IN ('blind','reference')", name="ck_platform_reference_mode"),
        UniqueConstraint("parent_id", "source_dataset_version", name="uq_platform_evaluation_revision"),
    )
    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    owner_id = Column(String, ForeignKey("user.id"), nullable=False, index=True)
    parent_id = Column(UUID(as_uuid=True), ForeignKey("platform_evaluation.id"), nullable=True)
    source_dataset_version = Column(Integer, nullable=True)
    revision = Column(Integer, nullable=False, default=1, server_default="1")
    name = Column(String(180), nullable=False)
    description = Column(Text, nullable=False, default="")
    # Where the questions come from (``schemas.platform.SourceDetails``): only
    # the filled-in fields, or null.
    source_details = Column(JSON, nullable=True)
    # The matching keys of ``source_details`` in lower-case English, e.g.
    # {"tradition": "geluk", "subject": "madhyamaka"}, written by
    # ``service.source_keys`` after a save; only model suggestions read them.
    source_keys = Column(JSON, nullable=True)
    task = Column(String(80), nullable=False)
    input_language = Column(String(40), nullable=False)
    output_language = Column(String(40), nullable=False)
    tags = Column(JSON, nullable=False, default=list)
    methods = Column(JSON, nullable=False, default=list)
    participant_access = Column(String(16), nullable=False, default="public")
    result_visibility = Column(String(16), nullable=False, default="public")
    status = Column(String(16), nullable=False, default="draft")
    prompt = Column(Text, nullable=True)
    skill_url = Column(Text, nullable=True)
    configurations = Column(JSON)
    # A draft's choice, {"name", "params"}. An attached benchmark's own Scorer replaces it.
    scorer = Column(JSON)
    model_ids = Column(JSON, nullable=False, default=list)
    judge_model_ids = Column(JSON, nullable=False, default=list)
    rubric = Column(Text, nullable=True)
    reference_mode = Column(String(16), nullable=False, default="blind", server_default="blind")
    arena_id = Column(UUID(as_uuid=True), ForeignKey("arena_challenge.id"), nullable=True, unique=True)
    benchmark_id = Column(UUID(as_uuid=True), ForeignKey("challenge.id"), nullable=True, unique=True)
    dataset_version = Column(Integer, nullable=False, default=0, server_default="0")
    benchmark_dataset_version = Column(Integer, nullable=True)
    # The exam paper the questions were copied from, and its version then.
    paper_id = Column(UUID(as_uuid=True), ForeignKey("platform_paper.id"), nullable=True, index=True)
    paper_version = Column(Integer, nullable=True)
    # People and an AI judge grade the same saved answers. ``shared_run_id``
    # is the AI run that made them, set once all are saved (no foreign key:
    # runs already refer to their evaluation).
    shared_answers = Column(Boolean, nullable=False, default=False, server_default="false")
    shared_run_id = Column(UUID(as_uuid=True), nullable=True)
    created_at = Column(DateTime, nullable=False, default=now)
    updated_at = Column(DateTime, nullable=False, default=now, onupdate=now)


class ModelAssistantUsage(Base):
    """How much of the platform-paid model assistant one user used on one
    day (UTC): the cap's count and what the calls cost."""

    __tablename__ = "model_assistant_usage"
    user_id = Column(String, ForeignKey("user.id"), primary_key=True)
    day = Column(DateTime, primary_key=True)
    messages = Column(Integer, nullable=False, default=0, server_default="0")
    cost_usd = Column(Numeric(12, 6), nullable=False, default=0, server_default="0")


class EvaluationMember(Base):
    __tablename__ = "platform_evaluation_member"
    evaluation_id = Column(UUID(as_uuid=True), ForeignKey("platform_evaluation.id", ondelete="CASCADE"), primary_key=True)
    user_id = Column(String, ForeignKey("user.id"), primary_key=True)
    added_by = Column(String, ForeignKey("user.id"), nullable=False)
    created_at = Column(DateTime, nullable=False, default=now)


class DatasetVersion(Base):
    __tablename__ = "platform_dataset_version"
    __table_args__ = (UniqueConstraint("evaluation_id", "version", name="uq_platform_dataset_version"),)
    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    evaluation_id = Column(UUID(as_uuid=True), ForeignKey("platform_evaluation.id"), nullable=False, index=True)
    version = Column(Integer, nullable=False)
    cases = Column(JSON, nullable=False)
    created_by = Column(String, ForeignKey("user.id"), nullable=False)
    created_at = Column(DateTime, nullable=False, default=now)


class CaseContribution(Base):
    __tablename__ = "platform_case_contribution"
    __table_args__ = (CheckConstraint("status IN ('pending','accepted','rejected')", name="ck_platform_case_status"),)
    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    evaluation_id = Column(UUID(as_uuid=True), ForeignKey("platform_evaluation.id"), nullable=False, index=True)
    user_id = Column(String, ForeignKey("user.id"), nullable=False)
    filename = Column(String(180), nullable=True)
    note = Column(Text, nullable=False, default="")
    cases = Column(JSON, nullable=False)
    status = Column(String(16), nullable=False, default="pending")
    review_note = Column(Text, nullable=True)
    reviewed_by = Column(String, ForeignKey("user.id"), nullable=True)
    reviewed_at = Column(DateTime, nullable=True)
    dataset_version = Column(Integer, nullable=True)
    created_at = Column(DateTime, nullable=False, default=now)


class AiRun(Base):
    __tablename__ = "platform_ai_run"
    __table_args__ = (
        CheckConstraint("budget_usd > 0 AND spent_usd >= 0", name="ck_platform_ai_budget"),
        CheckConstraint("status IN ('queued','running','completed','failed','cancelled','budget_exhausted')", name="ck_platform_ai_status"),
        Index("uq_platform_active_ai_run", "evaluation_id", unique=True,
              postgresql_where=text("status IN ('queued','running')"),
              sqlite_where=text("status IN ('queued','running')")),
        UniqueConstraint("created_by", "request_id", name="uq_platform_ai_request"),
        CheckConstraint("reference_mode IN ('blind','reference')", name="ck_platform_run_reference_mode"),
    )
    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    evaluation_id = Column(UUID(as_uuid=True), ForeignKey("platform_evaluation.id"), nullable=False, index=True)
    created_by = Column(String, ForeignKey("user.id"), nullable=False)
    request_id = Column(String(100), nullable=True)
    source_run_id = Column(UUID(as_uuid=True), ForeignKey("platform_ai_run.id"), nullable=True)
    status = Column(String(24), nullable=False, default="queued")
    model_ids = Column(JSON, nullable=False)
    judge_model_ids = Column(JSON, nullable=False)
    rubric = Column(Text, nullable=False)
    rubric_version = Column(String(64), nullable=False)
    judging_protocol = Column(String(80), nullable=False)
    judge_instructions = Column(Text, nullable=False)
    generation_settings = Column(JSON, nullable=False)
    reference_mode = Column(String(16), nullable=False, default="blind")
    reference_set_hash = Column(String(64), nullable=True)
    answer_set_hash = Column(String(64), nullable=False)
    answer_content_hash = Column(String(64), nullable=True)
    pairing_protocol = Column(String(80), nullable=False)
    pairings = Column(JSON, nullable=False)
    generate_all_answers = Column(Boolean, nullable=False, default=False)
    expected_answers = Column(Integer, nullable=False)
    answer_count = Column(Integer, nullable=False, default=0)
    prompt = Column(Text, nullable=False)
    dataset_version = Column(Integer, nullable=False)
    # Input/price snapshots make a queued run independent of later edits.
    inputs = Column(JSON, nullable=False)
    prices = Column(JSON, nullable=False)
    max_pairs = Column(Integer, nullable=False)
    total_pairs = Column(Integer, nullable=False)
    completed_pairs = Column(Integer, nullable=False, default=0)
    failed_pairs = Column(Integer, nullable=False, default=0)
    budget_usd = Column(Numeric(16, 8), nullable=False)
    spent_usd = Column(Numeric(16, 8), nullable=False, default=0)
    candidate_spent_usd = Column(Numeric(16, 8), nullable=False, default=0)
    judge_spent_usd = Column(Numeric(16, 8), nullable=False, default=0)
    cost_complete = Column(Boolean, nullable=False, default=True)
    cancel_requested = Column(Boolean, nullable=False, default=False)
    error = Column(Text, nullable=True)
    created_at = Column(DateTime, nullable=False, default=now)
    started_at = Column(DateTime, nullable=True)
    heartbeat_at = Column(DateTime, nullable=True)
    completed_at = Column(DateTime, nullable=True)


class AiAnswer(Base):
    """A single generated answer, reused across pairings and paired judge runs."""
    __tablename__ = "platform_ai_answer"
    __table_args__ = (UniqueConstraint("run_id", "input_id", "model_id", name="uq_platform_ai_answer"),)
    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    run_id = Column(UUID(as_uuid=True), ForeignKey("platform_ai_run.id"), nullable=False, index=True)
    input_id = Column(String(100), nullable=False)
    model_id = Column(String, nullable=False)
    output = Column(Text, nullable=False)
    output_sha256 = Column(String(64), nullable=False)
    usage = Column(JSON, nullable=False)
    created_at = Column(DateTime, nullable=False, default=now)


class AiComparison(Base):
    __tablename__ = "platform_ai_comparison"
    __table_args__ = (UniqueConstraint("run_id", "sequence", name="uq_platform_ai_sequence"),)
    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    run_id = Column(UUID(as_uuid=True), ForeignKey("platform_ai_run.id"), nullable=False, index=True)
    sequence = Column(Integer, nullable=False)
    input_text = Column(Text, nullable=False)
    input_id = Column(String(100), nullable=False)
    model_a = Column(String, nullable=False)
    model_b = Column(String, nullable=False)
    output_a = Column(Text, nullable=True)
    output_b = Column(Text, nullable=True)
    usage_a = Column(JSON, nullable=True)
    usage_b = Column(JSON, nullable=True)
    judgements = Column(JSON, nullable=False, default=list)
    result = Column(String(16), nullable=True)
    status = Column(String(16), nullable=False, default="pending")
    error = Column(Text, nullable=True)
    created_at = Column(DateTime, nullable=False, default=now)
    completed_at = Column(DateTime, nullable=True)


class ResourceSuggestion(Base):
    """Every Resources entry: the curated directory and community suggestions.

    ``source`` is empty for a community suggestion. ``accepted`` entries are
    public; ``archived`` ones were public and can be restored. ``slug`` is the
    readable public id of the initial entries; the others use ``id``.
    """
    __tablename__ = "platform_resource_suggestion"
    __table_args__ = (
        CheckConstraint("status IN ('pending','accepted','rejected','archived')", name="ck_platform_resource_status"),
        UniqueConstraint("slug", name="uq_platform_resource_slug"),
    )
    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    slug = Column(String(120), nullable=True)
    user_id = Column(String, ForeignKey("user.id"), nullable=True)
    name = Column(String(180), nullable=False)
    url = Column(Text, nullable=True)
    category = Column(String(32), nullable=False)
    description = Column(Text, nullable=False)
    languages = Column(JSON, nullable=False, default=list)
    tags = Column(JSON, nullable=False, default=list)
    contact = Column(String(320), nullable=True)
    license = Column(String(200), nullable=True)
    workflow = Column(JSON, nullable=True)
    links = Column(JSON, nullable=False, default=list, server_default=text("'[]'"))
    source = Column(String(120), nullable=True)
    status = Column(String(16), nullable=False, default="pending")
    review_note = Column(Text, nullable=True)
    reviewed_by = Column(String, ForeignKey("user.id"), nullable=True)
    reviewed_at = Column(DateTime, nullable=True)
    created_at = Column(DateTime, nullable=False, default=now)
    updated_by = Column(String, ForeignKey("user.id"), nullable=True)
    updated_at = Column(DateTime, nullable=True)


class FundingPledge(Base):
    __tablename__ = "platform_funding_pledge"
    __table_args__ = (CheckConstraint("amount_usd > 0", name="ck_platform_pledge_amount"),)
    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    user_id = Column(String, ForeignKey("user.id"), nullable=False)
    amount_usd = Column(Numeric(16, 2), nullable=False)
    frequency = Column(String(16), nullable=False)
    focus = Column(String(180), nullable=True)
    contact = Column(String(320), nullable=True)
    note = Column(Text, nullable=True)
    created_at = Column(DateTime, nullable=False, default=now)


class FundingSnapshot(Base):
    __tablename__ = "platform_funding_snapshot"
    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    remaining_usd = Column(Numeric(16, 2), nullable=False)
    spent_usd = Column(Numeric(16, 2), nullable=True)
    reset_at = Column(DateTime, nullable=True)
    source = Column(Text, nullable=False)
    updated_by = Column(String, ForeignKey("user.id"), nullable=False)
    updated_at = Column(DateTime, nullable=False, default=now)


class Term(Base):
    """Names of a task or context tag in each UI language.

    ``key`` is what evaluations store (``platform_evaluation.task`` or an entry
    of ``tags``); it never changes, so renaming or translating a term leaves
    every evaluation that uses it alone. ``names`` maps a UI language code
    (``service.platform_terms.LANGUAGES``) to the name in that language.
    Built-in tasks are not stored here: the frontend has their names.
    """
    __tablename__ = "platform_term"
    __table_args__ = (CheckConstraint("kind IN ('task','tag')", name="ck_platform_term_kind"),)
    kind = Column(String(10), primary_key=True)
    key = Column(String(80), primary_key=True)
    names = Column(JSON, nullable=False, default=dict)
    # The language the creator wrote the first name in.
    source_language = Column(String(10), nullable=True)
    created_by = Column(String, ForeignKey("user.id"), nullable=True)
    created_at = Column(DateTime, nullable=False, default=now)
    updated_at = Column(DateTime, nullable=False, default=now)


class MistakeReport(Base):
    """An AI mistake that a visitor reported, with or without an account.

    Only administrators read reports; nothing here is public. ``reference``
    is the short code the visitor sees. No network address is stored.
    """
    __tablename__ = "platform_mistake_report"
    __table_args__ = (
        CheckConstraint("status IN ('new','read','kept','not_usable')", name="ck_platform_report_status"),
        CheckConstraint("task IN ('knowledge','translation','transcription','other')", name="ck_platform_report_task"),
    )
    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    reference = Column(String(16), nullable=False, unique=True)
    task = Column(String(20), nullable=False)
    ai_name = Column(String(200), nullable=True)
    language = Column(String(200), nullable=True)
    question = Column(Text, nullable=False)
    answer = Column(Text, nullable=False)
    problem = Column(Text, nullable=False)
    source = Column(Text, nullable=True)
    conversation_url = Column(String(2000), nullable=True)
    email = Column(String(320), nullable=True)
    ui_language = Column(String(10), nullable=True)
    user_id = Column(String, ForeignKey("user.id", ondelete="SET NULL"), nullable=True, index=True)
    status = Column(String(16), nullable=False, default="new", server_default="new")
    created_at = Column(DateTime, nullable=False, default=now, index=True)
    updated_by = Column(String, ForeignKey("user.id", ondelete="SET NULL"), nullable=True)
    updated_at = Column(DateTime, nullable=True)


class HelpRequest(Base):
    """A signed-in person's request for help with an evaluation: their answers
    on the Get help page and the plan the page showed them."""
    __tablename__ = "platform_help_request"
    __table_args__ = (
        CheckConstraint("status IN ('new','in_contact','plan_agreed','closed')", name="ck_platform_help_status"),
    )
    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    reference = Column(String(16), nullable=False, unique=True)
    user_id = Column(String, ForeignKey("user.id", ondelete="CASCADE"), nullable=False, index=True)
    answers = Column(JSON, nullable=False)
    plan = Column(Text, nullable=False, default="")
    ui_language = Column(String(10), nullable=True)
    status = Column(String(16), nullable=False, default="new", server_default="new")
    # A short note from the team that the requester sees, and the evaluation
    # the request led to, when there is one.
    team_note = Column(String(500), nullable=True)
    evaluation_id = Column(String(100), nullable=True)
    withdrawn = Column(Boolean, nullable=False, default=False, server_default=text("false"))
    created_at = Column(DateTime, nullable=False, default=now, index=True)
    updated_by = Column(String, ForeignKey("user.id", ondelete="SET NULL"), nullable=True)
    updated_at = Column(DateTime, nullable=True)


class Gift(Base):
    """A card gift that a visitor started: their wish for its use and how to
    name them. The payment happens on an outside payment page; an
    administrator marks it received by hand. A name is public only when the
    gift is received, the donor asked to be named and an administrator
    approved the name. The amount is never public."""
    __tablename__ = "platform_gift"
    __table_args__ = (
        CheckConstraint("status IN ('started','received','not_received')", name="ck_platform_gift_status"),
        CheckConstraint("purpose IN ('general','testing','graders')", name="ck_platform_gift_purpose"),
        CheckConstraint("amount_received IS NULL OR amount_received > 0", name="ck_platform_gift_amount"),
    )
    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    reference = Column(String(16), nullable=False, unique=True)
    purpose = Column(String(16), nullable=False)
    show_name = Column(Boolean, nullable=False, default=False, server_default=text("false"))
    display_name = Column(String(120), nullable=True)
    name_approved = Column(Boolean, nullable=False, default=False, server_default=text("false"))
    email = Column(String(320), nullable=True)
    ui_language = Column(String(10), nullable=True)
    user_id = Column(String, ForeignKey("user.id", ondelete="SET NULL"), nullable=True, index=True)
    status = Column(String(16), nullable=False, default="started", server_default="started")
    # Entered by an administrator from the payment provider's records.
    amount_received = Column(Numeric(16, 2), nullable=True)
    currency = Column(String(3), nullable=False, default="CAD", server_default="CAD")
    created_at = Column(DateTime, nullable=False, default=now, index=True)
    updated_by = Column(String, ForeignKey("user.id", ondelete="SET NULL"), nullable=True)
    updated_at = Column(DateTime, nullable=True)


class Gap(Base):
    """Something that all or most AI models get wrong, written by the team.

    Public unless ``status`` is ``draft``. The words are the team's own,
    never a report's text; ``report_refs`` (report references) are only for
    administrators. ``links`` go out only when ``links_checked``; a name in
    ``filled_by`` only when ``filled_by_agreed``. "Tested again" links the
    test before and the test after, which use the same exam paper and version.
    """
    __tablename__ = "platform_gap"
    __table_args__ = (
        CheckConstraint("status IN ('draft','confirmed','writing','retested')", name="ck_platform_gap_status"),
        CheckConstraint("task IN ('knowledge','translation','transcription','other')", name="ck_platform_gap_task"),
    )
    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    reference = Column(String(16), nullable=False, unique=True)
    title = Column(String(200), nullable=False)
    description = Column(Text, nullable=False)
    task = Column(String(20), nullable=False)
    language = Column(String(200), nullable=True)
    tradition = Column(String(200), nullable=True)
    status = Column(String(16), nullable=False, default="draft", server_default="draft")
    filled_by = Column(String(200), nullable=True)
    filled_by_agreed = Column(Boolean, nullable=False, default=False, server_default=text("false"))
    filled_by_consent = Column(String(500), nullable=True)
    links = Column(JSON, nullable=False, default=list)
    links_checked = Column(Boolean, nullable=False, default=False, server_default=text("false"))
    note = Column(Text, nullable=True)
    test_id = Column(String(100), nullable=True)
    retest_id = Column(String(100), nullable=True)
    # {"bo": {"title", "description", "note", "checked"}, "zh-Hans": ...}
    translations = Column(JSON, nullable=False, default=dict)
    report_refs = Column(JSON, nullable=False, default=list)
    created_by = Column(String, ForeignKey("user.id", ondelete="SET NULL"), nullable=True)
    created_at = Column(DateTime, nullable=False, default=now, index=True)
    updated_by = Column(String, ForeignKey("user.id", ondelete="SET NULL"), nullable=True)
    updated_at = Column(DateTime, nullable=True)


class GapOffer(Base):
    """An offer to help write about a gap, sent without an account. Only
    administrators read it; offers older than a year are deleted."""
    __tablename__ = "platform_gap_offer"
    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    reference = Column(String(16), nullable=False, unique=True)
    gap_id = Column(UUID(as_uuid=True), ForeignKey("platform_gap.id", ondelete="CASCADE"), nullable=False, index=True)
    message = Column(Text, nullable=False)
    contact = Column(String(320), nullable=True)
    ui_language = Column(String(10), nullable=True)
    user_id = Column(String, ForeignKey("user.id", ondelete="SET NULL"), nullable=True)
    created_at = Column(DateTime, nullable=False, default=now, index=True)
