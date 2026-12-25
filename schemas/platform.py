"""Small, stable API contract shared by Find AI, Evaluate AI and Studio."""
from decimal import Decimal
from typing import Annotated, Any, Literal, Optional
from urllib.parse import urlsplit
import datetime
import uuid

from pydantic import AfterValidator, BaseModel, ConfigDict, Field, StringConstraints, field_serializer, field_validator, model_validator

from service import scorer_catalogue

Method = Literal["human", "ai", "script"]
Access = Literal["public", "team"]
Task = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=80)]
Name = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=180)]
Language = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=40)]
Tag = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=80)]


class Fields(BaseModel):
    model_config = ConfigDict(extra="forbid", protected_namespaces=())


def safe_url(value):
    if value is None:
        return value
    parts = urlsplit(value)
    if parts.scheme not in ("http", "https") or not parts.hostname or parts.username or parts.password:
        raise ValueError("Use a public http or https URL without credentials.")
    return value


class HumanConfiguration(Fields):
    prompt: str = Field("", max_length=4000)
    name: Name
    model_id: Name
    package_id: Optional[Name] = None
    harness: Name = "direct-v1"
    temperature: float = Field(0, ge=0, le=2)
    max_tokens: int = Field(4096, ge=256, le=16384, strict=True)


class ScorerChoice(Fields):
    """The Scorer for script scoring; ``params`` gets the Scorer's defaults filled in."""

    name: Name
    params: dict[str, Any] = Field(default_factory=dict)

    @model_validator(mode="after")
    def known_scorer(self):
        try:
            self.params = scorer_catalogue.validate_params(self.name, self.params)
        except scorer_catalogue.ScorerError as exc:
            raise ValueError(str(exc)) from None
        return self


Short = Annotated[str, StringConstraints(strip_whitespace=True, max_length=200)]
Long = Annotated[str, StringConstraints(strip_whitespace=True, max_length=2000)]


class SourceDetails(Fields):
    """Where an evaluation's questions come from, in the evaluation's own
    language: e.g. a Geluk college's year-three Madhyamaka exam. Every field
    is optional. Voters see it; models are never given it."""

    tradition: Optional[Short] = None
    monastery: Optional[Short] = None
    college: Optional[Short] = None
    textbook_tradition: Optional[Short] = None
    subject: Optional[Short] = None
    class_level: Optional[Short] = None
    texts_covered: Optional[Long] = None
    exam_type: Optional[Short] = None
    compiled_by: Optional[Short] = None
    year: Optional[Annotated[str, StringConstraints(strip_whitespace=True, max_length=40)]] = None
    permission: Optional[Long] = None
    voter_notes: Optional[Annotated[str, StringConstraints(strip_whitespace=True, max_length=4000)]] = None

    def stored(self):
        """The filled-in fields, or None when there are none."""
        values = {key: value for key, value in self.model_dump().items() if value}
        return values or None


def allowed_methods(values):
    """One way of grading, or people and an AI judge on the same answers."""
    values = list(dict.fromkeys(values))
    if len(values) > 1 and set(values) != {"human", "ai"}:
        raise ValueError("Choose people, an AI judge, or both. Grading by a program cannot be combined with them.")
    # Always in the same order, whichever was chosen first.
    return ["human", "ai"] if len(values) > 1 else values


Methods = Annotated[list[Method], Field(min_length=1, max_length=3), AfterValidator(allowed_methods)]


class DraftContext(Fields):
    """What step 3 of the Studio form knows about the evaluation being set up."""

    task: Task
    input_language: Language
    output_language: Language
    methods: Methods
    needs_tools: bool = False
    source_details: Optional[SourceDetails] = None


ModelId = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=200)]


class ModelSuggestionRequest(Fields):
    """``POST /platform/model-suggestions``: the draft and what to optimise."""

    context: DraftContext
    goal: Literal["best", "field", "cheap"] = "best"
    budget_usd: Optional[Decimal] = Field(None, gt=0, le=100000)
    count: int = Field(6, ge=2, le=20)
    include_ids: list[ModelId] = Field(default_factory=list, max_length=20)
    exclude_ids: list[ModelId] = Field(default_factory=list, max_length=100)


class AssistantMessage(Fields):
    role: Literal["user", "assistant"]
    text: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=2000)]


class AssistantGoal(Fields):
    """The form's fixed "what matters most" step: the server suggests models
    from it before the assistant writes a word."""

    goal: Literal["best", "field", "cheap"]
    budget_usd: Optional[Decimal] = Field(None, gt=0, le=100000)


class ModelAssistantRequest(Fields):
    """``POST /platform/model-assistant``: the draft and the chat so far, the
    newest message last. The server keeps no transcript."""

    context: DraftContext
    locale: Literal["en", "bo", "zh-Hans", "zh-Hant"] = "en"
    messages: list[AssistantMessage] = Field(min_length=1, max_length=20)
    suggest: Optional[AssistantGoal] = None

    @model_validator(mode="after")
    def ends_with_user(self):
        if self.messages[-1].role != "user":
            raise ValueError("The last message must be the user's.")
        if sum(len(message.text) for message in self.messages) > 16000:
            raise ValueError("The conversation is too long; start over.")
        return self


class TermNames(Fields):
    """A task's or tag's name in each UI language (en, bo, zh-Hans, zh-Hant)."""
    names: dict[str, Optional[str]] = Field(max_length=10)


class TermCreate(TermNames):
    kind: Literal["task", "tag"]
    # The language the person wrote in; their name there becomes a tag's key.
    source_language: Optional[str] = Field(None, max_length=10)


class EvaluationCreate(Fields):
    # The questions, kind of work and languages then come from this paper.
    paper_id: Optional[uuid.UUID] = None
    configurations: Optional[list[HumanConfiguration]] = Field(None, min_length=2, max_length=20)
    scorer: Optional[ScorerChoice] = None
    name: Name
    description: str = Field("", max_length=5000)
    source_details: Optional[SourceDetails] = None
    task: Task
    input_language: Language
    output_language: Language
    tags: list[Tag] = Field(default_factory=list, max_length=30)
    methods: Methods
    participant_access: Access = "public"
    result_visibility: Access = "public"
    prompt: Optional[str] = Field(None, max_length=16000)
    skill_url: Optional[str] = Field(None, max_length=2000)
    model_ids: list[Name] = Field(default_factory=list, max_length=20)
    judge_model_ids: list[Name] = Field(default_factory=list, max_length=3)
    rubric: Optional[str] = Field(None, max_length=8000)
    reference_mode: Literal["blind", "reference"] = "blind"
    # Convenience for clients; spending only occurs through POST /runs.
    budget_usd: Optional[Decimal] = Field(None, gt=0, le=100)

    @field_validator("tags", "model_ids", "judge_model_ids")
    @classmethod
    def distinct(cls, values):
        return list(dict.fromkeys(values))

    @field_serializer("source_details")
    def compact_source_details(self, value):
        return value.stored() if value else None

    @field_validator("skill_url")
    @classmethod
    def validate_skill_url(cls, value):
        return safe_url(value)

    @model_validator(mode="after")
    def prompt_or_skill(self):
        if self.prompt and self.skill_url:
            raise ValueError("Choose written instructions or an imported skill, not both.")
        return self


PaperKind = Literal["written", "translations", "letters", "pages", "recordings", "other"]
PaperLabel = Annotated[str, StringConstraints(strip_whitespace=True, max_length=200)]


class PaperFields(Fields):
    @model_validator(mode="after")
    def shared_with_credit(self):
        if self.access == "public" and not (self.maker and self.license and self.rights_confirmed):
            raise ValueError("To share a paper with everyone, say who made it, choose a license and confirm that you may share it.")
        return self


class PaperCreate(PaperFields):
    name: Name
    description: str = Field("", max_length=5000)
    kind: PaperKind
    # Read for the kind "other" only; the other kinds have one task each.
    task: Optional[Task] = None
    input_language: Language
    output_language: Language
    access: Literal["private", "public"] = "private"
    maker: Optional[PaperLabel] = None
    license: Optional[PaperLabel] = None
    rights_confirmed: bool = False


class PaperPatch(Fields):
    name: Optional[Name] = None
    description: Optional[str] = Field(None, max_length=5000)
    access: Optional[Literal["private", "public"]] = None
    maker: Optional[PaperLabel] = None
    license: Optional[PaperLabel] = None
    writing_rules: Optional[str] = Field(None, max_length=5000)
    rights_confirmed: Optional[bool] = None


class TextSave(Fields):
    """One text of the correction page, also while it is being written."""
    file: str = Field(min_length=1, max_length=1000)
    text: str = Field("", max_length=20000)
    status: Literal["started", "done", "unclear"]
    # The letter of the draft it began with; None without a draft.
    draft: Optional[str] = Field(None, max_length=8)
    # The one the page has read; 0 for a file nobody has begun.
    revision: int = Field(ge=0)


class TextCheck(Fields):
    file: str = Field(min_length=1, max_length=1000)
    text: str = Field("", max_length=20000)
    status: Literal["done", "unclear"]
    revision: int = Field(ge=1)


class AnswerMark(Fields):
    """Selected words of an answer and what is wrong with them."""
    start: int = Field(ge=0)
    end: int = Field(ge=1)
    note: str = Field(min_length=1, max_length=2000)


class AnswerGradeSave(Fields):
    answer: uuid.UUID
    score: Optional[int] = Field(None, ge=0, le=100)
    verdict: Optional[Literal["correct", "partly", "wrong"]] = None
    note: str = Field("", max_length=4000)
    marks: list[AnswerMark] = Field(default_factory=list, max_length=50)
    # The one the page has read; 0 for an answer the person has not graded.
    revision: int = Field(ge=0)


class GradesSave(Fields):
    """One person's grades of the answers to one question."""
    question: str = Field(min_length=1, max_length=1000)
    grades: list[AnswerGradeSave] = Field(min_length=1, max_length=50)


GuidePoint = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=1000)]


class AnswerGuide(Fields):
    """What a person or an AI needs to grade other answers to the question."""
    must: list[GuidePoint] = Field(default_factory=list, max_length=20)
    wrong: list[GuidePoint] = Field(default_factory=list, max_length=20)
    sources: list[GuidePoint] = Field(default_factory=list, max_length=20)


class KeyStart(Fields):
    """Propose the correct answers, with an AI or (without ``model_id``)
    only from what the experts marked and wrote."""
    request_id: uuid.UUID
    model_id: Optional[str] = Field(None, max_length=200)
    # The highest cost that the person saw.
    max_usd: Decimal = Field(0, ge=0, le=1000)


class KeyConfirm(Fields):
    """A person says that this answer is correct."""
    question: str = Field(min_length=1, max_length=1000)
    # The proposed or earlier answer; None for one the person writes.
    id: Optional[uuid.UUID] = None
    revision: int = Field(0, ge=0)
    tradition: str = Field("", max_length=120)
    text: str = Field(min_length=1, max_length=20000)
    guide: AnswerGuide = Field(default_factory=AnswerGuide)


class ChoicesStart(Fields):
    """Make multiple choice, check whether the choices give the answer away,
    or write those again that do. The site chooses the AIs for the check."""
    request_id: uuid.UUID
    purpose: Literal["choices", "giveaway", "rewrite"]
    model_id: Optional[str] = Field(None, max_length=200)
    max_usd: Decimal = Field(ge=0, le=1000)

    @model_validator(mode="after")
    def names_an_ai(self):
        if self.purpose != "giveaway" and not self.model_id:
            raise ValueError("Choose an AI.")
        return self


class ChoiceText(Fields):
    id: str = Field(max_length=64)
    text: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=1000)]


class ChoicesConfirm(Fields):
    """A person says that the question and its choices are right. A wrong
    choice that is left out is removed."""
    id: uuid.UUID
    revision: int = Field(ge=1)
    text: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=2000)]
    point: GuidePoint
    choices: list[ChoiceText] = Field(min_length=1, max_length=8)


class JudgeStart(Fields):
    """Try an AI judge on answers that people graded, or let the one that is
    turned on grade the others."""
    request_id: uuid.UUID
    purpose: Literal["trial", "judge"]
    model_id: Optional[str] = Field(None, max_length=200)
    # Whether the judge gets the correct answers.
    with_key: bool = False
    max_usd: Decimal = Field(ge=0, le=1000)


class JudgeUse(Fields):
    """The agreement that the person saw."""
    same: int = Field(ge=0)
    answers: int = Field(ge=0)


class DraftsStart(Fields):
    """AIs for the drafts of a paper's texts: chosen ones, or ``again`` for
    the drafts that are still missing."""
    request_id: uuid.UUID
    model_ids: list[str] = Field(default_factory=list, max_length=6)
    files: Literal["practice", "all"] = "practice"
    again: bool = False
    # The highest cost that the person saw.
    max_usd: Decimal = Field(ge=0, le=1000)

    @model_validator(mode="after")
    def names_ais_or_again(self):
        if self.again == bool(self.model_ids) or len(set(self.model_ids)) != len(self.model_ids):
            raise ValueError("Choose the AIs, each once.")
        return self


class EvaluationPatch(Fields):
    configurations: Optional[list[HumanConfiguration]] = Field(None, min_length=2, max_length=20)
    scorer: Optional[ScorerChoice] = None
    name: Optional[Name] = None
    description: Optional[str] = Field(None, max_length=5000)
    # Null clears it.
    source_details: Optional[SourceDetails] = None
    task: Optional[Task] = None
    input_language: Optional[Language] = None
    output_language: Optional[Language] = None
    tags: Optional[list[Tag]] = Field(None, max_length=30)
    methods: Optional[Methods] = None
    participant_access: Optional[Access] = None
    result_visibility: Optional[Access] = None
    prompt: Optional[str] = Field(None, max_length=16000)
    skill_url: Optional[str] = Field(None, max_length=2000)
    model_ids: Optional[list[Name]] = Field(None, max_length=20)
    judge_model_ids: Optional[list[Name]] = Field(None, max_length=3)
    rubric: Optional[str] = Field(None, max_length=8000)
    reference_mode: Optional[Literal["blind", "reference"]] = None
    status: Optional[Literal["archived"]] = None

    @field_validator("skill_url")
    @classmethod
    def validate_skill_url(cls, value):
        return safe_url(value)

    @field_serializer("source_details")
    def compact_source_details(self, value):
        return value.stored() if value else None


class MemberAdd(Fields):
    user_id: Optional[str] = Field(None, min_length=1, max_length=320)
    username_or_email: Optional[str] = Field(None, min_length=1, max_length=320)

    @model_validator(mode="after")
    def one_identifier(self):
        if bool(self.user_id) == bool(self.username_or_email):
            raise ValueError("Supply a user id or username/email.")
        return self


class Review(Fields):
    decision: Literal["accepted", "rejected"]
    note: str = Field("", max_length=3000)


class AiRunCreate(Fields):
    budget_usd: Decimal = Field(..., gt=0, le=100, max_digits=12, decimal_places=6)
    max_pairs: int = Field(20, ge=1, le=10000)
    judge_model_ids: Optional[list[Name]] = Field(None, min_length=1, max_length=3)
    rubric: Optional[str] = Field(None, min_length=1, max_length=8000)
    request_id: Optional[str] = Field(None, min_length=8, max_length=100)
    reference_mode: Optional[Literal["blind", "reference"]] = None
    source_run_id: Optional[uuid.UUID] = None
    generate_all_answers: bool = False


class WorkflowSetup(Fields):
    task: Task
    input_language: Language
    output_language: Language
    model_ids: list[Name] = Field(default_factory=list, max_length=20)
    prompt: Optional[str] = Field(None, max_length=16000)
    skill_urls: list[str] = Field(default_factory=list, max_length=10)
    steps: list[Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=3000)]] = Field(min_length=1, max_length=20)
    evaluation_id: Optional[str] = Field(None, min_length=1, max_length=100)
    notes: Optional[str] = Field(None, max_length=3000)

    @field_validator("skill_urls")
    @classmethod
    def validate_skill_urls(cls, values):
        if any(len(value) > 2000 for value in values):
            raise ValueError("Skill links must be at most 2,000 characters.")
        return list(dict.fromkeys(safe_url(value) for value in values))


class ResourceCreate(Fields):
    name: Name
    url: Optional[str] = Field(None, max_length=2000)
    category: Literal["projects", "tools", "datasets", "guides", "workflows"]
    description: str = Field(..., min_length=10, max_length=3000)
    languages: list[Tag] = Field(default_factory=list, max_length=25)
    tags: list[Tag] = Field(default_factory=list, max_length=30)
    contact: Optional[str] = Field(None, max_length=320)
    license: Optional[str] = Field(None, max_length=200)
    workflow: Optional[WorkflowSetup] = None

    @field_validator("url")
    @classmethod
    def validate_url(cls, value):
        return safe_url(value)

    @model_validator(mode="after")
    def validate_workflow(self):
        if self.category == "workflows" and self.workflow is None:
            raise ValueError("A workflow needs its task, languages and steps.")
        if self.category != "workflows" and (self.workflow is not None or not self.url):
            raise ValueError("Other resources need a website URL and cannot contain workflow setup fields.")
        return self


class ResourceLink(Fields):
    label: Tag
    url: str = Field(..., max_length=2000)

    @field_validator("url")
    @classmethod
    def validate_url(cls, value):
        return safe_url(value)


class ResourceWrite(ResourceCreate):
    """An admin's whole entry. Leaving ``links`` out of an edit keeps them."""
    links: Optional[list[ResourceLink]] = Field(None, max_length=10)


class ResourceStatus(Fields):
    status: Literal["accepted", "archived"]


class PledgeCreate(Fields):
    amount_usd: Decimal = Field(..., gt=0, le=1000000, max_digits=12, decimal_places=2)
    frequency: Literal["once", "monthly"]
    focus: Optional[str] = Field(None, max_length=180)
    contact: Optional[str] = Field(None, max_length=320)
    note: Optional[str] = Field(None, max_length=3000)


class BudgetUpdate(Fields):
    remaining_usd: Decimal = Field(..., ge=0, le=10000000, max_digits=12, decimal_places=2)
    spent_usd: Optional[Decimal] = Field(None, ge=0, le=10000000, max_digits=12, decimal_places=2)
    reset_at: Optional[datetime.datetime] = None
    source: str = Field(..., min_length=5, max_length=2000)


# Forms that anyone can send (Report an AI mistake, Give) and the Get help
# request. Every field has a maximum length, and ``Fields`` refuses unknown
# fields. ``leave_empty`` is a field people never see: a request that fills
# it is refused.
ShortText = Annotated[str, StringConstraints(strip_whitespace=True, max_length=200)]
UiLanguage = Annotated[str, StringConstraints(strip_whitespace=True, max_length=10)]


def _email(value):
    if value is None:
        return value
    value = value.strip()
    if not value:
        return None
    if len(value) > 320 or value.count("@") != 1 or " " in value or "." not in value.split("@")[1]:
        raise ValueError("Write a full email address, or leave the field empty.")
    return value


def _blank_to_none(value):
    if isinstance(value, str) and not value.strip():
        return None
    return value


class MistakeReportCreate(Fields):
    task: Literal["knowledge", "translation", "transcription", "other"]
    ai_name: Optional[ShortText] = None
    language: Optional[ShortText] = None
    question: str = Field(..., min_length=1, max_length=5000)
    answer: str = Field(..., min_length=1, max_length=10000)
    problem: str = Field(..., min_length=1, max_length=5000)
    source: Optional[str] = Field(None, max_length=2000)
    conversation_url: Optional[str] = Field(None, max_length=2000)
    email: Optional[str] = Field(None, max_length=320)
    may_share: bool
    ui_language: Optional[UiLanguage] = None
    leave_empty: Optional[str] = Field(None, max_length=200)

    _blank = field_validator("ai_name", "language", "source", "conversation_url", "ui_language", mode="before")(_blank_to_none)
    _mail = field_validator("email")(_email)

    @field_validator("question", "answer", "problem")
    @classmethod
    def _filled(cls, value):
        if not value.strip():
            raise ValueError("This field is required.")
        return value.strip()

    @field_validator("conversation_url")
    @classmethod
    def _url(cls, value):
        return safe_url(value.strip()) if value else value

    @field_validator("may_share")
    @classmethod
    def _consent(cls, value):
        if value is not True:
            raise ValueError("Confirm that you may share this text.")
        return value


class HelpRequestCreate(Fields):
    goal: str = Field(..., min_length=1, max_length=2000)
    task: Task
    input_language: Optional[Language] = None
    output_language: Optional[Language] = None
    material_kind: Literal["own", "benchmark", "none"]
    material: Optional[str] = Field(None, max_length=3000)
    has_answers: Literal["yes", "some", "no"]
    graders: Literal["own", "need_help", "unsure"]
    limit_usd: Optional[Decimal] = Field(None, ge=0, le=1000000, max_digits=12, decimal_places=2)
    requirements: Optional[str] = Field(None, max_length=3000)
    plan: str = Field("", max_length=20000)
    ui_language: Optional[UiLanguage] = None

    _blank = field_validator("input_language", "output_language", "material", "requirements", "ui_language", mode="before")(_blank_to_none)

    @field_validator("goal")
    @classmethod
    def _goal(cls, value):
        if not value.strip():
            raise ValueError("Say what you want to find out.")
        return value.strip()


class GiftCreate(Fields):
    purpose: Literal["general", "testing", "graders"]
    show_name: bool = False
    display_name: Optional[str] = Field(None, max_length=120)
    email: Optional[str] = Field(None, max_length=320)
    ui_language: Optional[UiLanguage] = None
    leave_empty: Optional[str] = Field(None, max_length=200)

    _blank = field_validator("display_name", "ui_language", mode="before")(_blank_to_none)
    _mail = field_validator("email")(_email)

    @model_validator(mode="after")
    def _name(self):
        if self.display_name:
            self.display_name = self.display_name.strip()
        if self.show_name and not self.display_name:
            raise ValueError("Write the name to show, or choose not to show a name.")
        if not self.show_name:
            self.display_name = None
        return self


class MistakeReportUpdate(Fields):
    status: Literal["new", "read", "kept", "not_usable"]


class HelpRequestUpdate(Fields):
    status: Optional[Literal["new", "in_contact", "plan_agreed", "closed"]] = None
    team_note: Optional[str] = Field(None, max_length=500)
    evaluation_id: Optional[str] = Field(None, max_length=100)


class GiftUpdate(Fields):
    status: Optional[Literal["started", "received", "not_received"]] = None
    amount_received: Optional[Decimal] = Field(None, gt=0, le=10000000, max_digits=12, decimal_places=2)
    display_name: Optional[str] = Field(None, max_length=120)
    name_approved: Optional[bool] = None
    show_name: Optional[bool] = None


# --- Gaps: what AI gets wrong ---------------------------------------------

GapTask = Literal["knowledge", "translation", "transcription", "other"]
GapStatus = Literal["draft", "confirmed", "writing", "retested"]
GAP_LANGUAGES = ("bo", "zh-Hans", "zh-Hant")


class GapLink(Fields):
    label: str = Field(..., min_length=1, max_length=120)
    url: str = Field(..., min_length=1, max_length=2000)

    @field_validator("url")
    @classmethod
    def _https(cls, value):
        value = safe_url(value.strip())
        if urlsplit(value).scheme != "https":
            raise ValueError("Use an https link.")
        return value


class GapTranslation(Fields):
    title: str = Field(..., min_length=1, max_length=200)
    description: str = Field(..., min_length=1, max_length=3000)
    note: Optional[str] = Field(None, max_length=2000)
    checked: bool = False


class GapUpdate(Fields):
    """A change to a gap. Every field is optional; the service checks the
    whole gap after the change."""
    title: Optional[str] = Field(None, min_length=1, max_length=200)
    description: Optional[str] = Field(None, min_length=1, max_length=3000)
    task: Optional[GapTask] = None
    language: Optional[ShortText] = None
    tradition: Optional[ShortText] = None
    status: Optional[GapStatus] = None
    filled_by: Optional[ShortText] = None
    filled_by_agreed: Optional[bool] = None
    filled_by_consent: Optional[str] = Field(None, max_length=500)
    links: Optional[list[GapLink]] = Field(None, max_length=10)
    links_checked: Optional[bool] = None
    note: Optional[str] = Field(None, max_length=2000)
    test_id: Optional[str] = Field(None, max_length=100)
    retest_id: Optional[str] = Field(None, max_length=100)
    translations: Optional[dict[Literal["bo", "zh-Hans", "zh-Hant"], GapTranslation]] = None
    report_refs: Optional[list[Annotated[str, StringConstraints(strip_whitespace=True, max_length=16)]]] = Field(None, max_length=50)

    _blank = field_validator("language", "tradition", "filled_by", "filled_by_consent", "note", "test_id", "retest_id", mode="before")(_blank_to_none)


class GapCreate(GapUpdate):
    title: str = Field(..., min_length=1, max_length=200)
    description: str = Field(..., min_length=1, max_length=3000)
    task: GapTask


class GapOfferCreate(Fields):
    message: str = Field(..., min_length=1, max_length=3000)
    contact: Optional[str] = Field(None, max_length=320)
    keep_contact: bool = False
    ui_language: Optional[UiLanguage] = None
    leave_empty: Optional[str] = Field(None, max_length=200)

    _blank = field_validator("contact", "ui_language", mode="before")(_blank_to_none)

    @field_validator("message")
    @classmethod
    def _filled(cls, value):
        if not value.strip():
            raise ValueError("Write a few words.")
        return value.strip()

    @model_validator(mode="after")
    def _consent(self):
        if self.contact and not self.keep_contact:
            raise ValueError("Tick the box so that the team may keep your contact, or leave the contact empty.")
        return self
