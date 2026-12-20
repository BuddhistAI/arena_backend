"""Names of tasks and context tags in each UI language.

Evaluations store a task or tag by its key. Built-in tasks are named by the
frontend's translations; every other task and every tag can have a row in
``platform_term`` with its name in each language. A key without a name in the
reader's language is shown by its name in another language, never left blank.
"""
import re
import unicodedata
import uuid

from fastapi import HTTPException

from models.platform import Evaluation, Term
from models.user import ADMIN_ROLE

# The UI languages; keep in step with the frontend's UI_LANGUAGES.
LANGUAGES = ("en", "bo", "zh-Hans", "zh-Hant")
KINDS = ("task", "tag")
MAX_NAME = 80

# The tags Studio always offers, keyed by their English name.
DEFAULT_TAG_NAMES = {
    "Tibetan Buddhism": {"bo": "བོད་བརྒྱུད་ནང་བསྟན།", "zh-Hans": "藏传佛教", "zh-Hant": "藏傳佛教"},
    "Theravāda": {"bo": "གནས་བརྟན་སྡེ་པ།", "zh-Hans": "上座部佛教", "zh-Hant": "上座部佛教"},
    "East Asian Buddhism": {"bo": "ཤར་ཨེ་ཤེ་ཡའི་ནང་བསྟན།", "zh-Hans": "东亚佛教", "zh-Hant": "東亞佛教"},
    "Mahāyāna": {"bo": "ཐེག་པ་ཆེན་པོ།", "zh-Hans": "大乘佛教", "zh-Hant": "大乘佛教"},
    "Vajrayāna": {"bo": "རྡོ་རྗེ་ཐེག་པ།", "zh-Hans": "金刚乘", "zh-Hant": "金剛乘"},
    "Early Buddhism": {"bo": "སྔ་དུས་ཀྱི་ནང་བསྟན།", "zh-Hans": "早期佛教", "zh-Hant": "早期佛教"},
    "Madhyamaka": {"bo": "དབུ་མ།", "zh-Hans": "中观", "zh-Hant": "中觀"},
    "Yogācāra": {"bo": "སེམས་ཙམ།", "zh-Hans": "瑜伽行派", "zh-Hant": "瑜伽行派"},
    "Abhidharma": {"bo": "མངོན་པ།", "zh-Hans": "阿毗达磨", "zh-Hant": "阿毗達磨"},
    "Abhidhamma": {"bo": "མངོན་པ། (པཱ་ལི།)", "zh-Hans": "阿毗达摩（巴利）", "zh-Hant": "阿毗達摩（巴利）"},
    "Vinaya": {"bo": "འདུལ་བ།", "zh-Hans": "戒律", "zh-Hant": "戒律"},
    "Meditation": {"bo": "སྒོམ།", "zh-Hans": "禅修", "zh-Hant": "禪修"},
    "Ethics": {"bo": "ཀུན་སྤྱོད།", "zh-Hans": "伦理", "zh-Hant": "倫理"},
    "Buddhist history": {"bo": "ནང་བསྟན་གྱི་ལོ་རྒྱུས།", "zh-Hans": "佛教史", "zh-Hant": "佛教史"},
    "Buddhist philosophy": {"bo": "ནང་པའི་ལྟ་གྲུབ།", "zh-Hans": "佛教哲学", "zh-Hant": "佛教哲學"},
    "Prajñāpāramitā": {"bo": "ཕར་ཕྱིན།", "zh-Hans": "般若波罗蜜多", "zh-Hant": "般若波羅蜜多"},
    "Lamrim": {"bo": "ལམ་རིམ།", "zh-Hans": "道次第", "zh-Hant": "道次第"},
    "Dzogchen": {"bo": "རྫོགས་ཆེན།", "zh-Hans": "大圆满", "zh-Hant": "大圓滿"},
    "Mahāmudrā": {"bo": "ཕྱག་རྒྱ་ཆེན་པོ།", "zh-Hans": "大手印", "zh-Hant": "大手印"},
    "Multiple traditions": {"bo": "ཆོས་ལུགས་སྣ་ཚོགས།", "zh-Hans": "多种传统", "zh-Hant": "多種傳統"},
}


def fold(value):
    text = unicodedata.normalize("NFD", str(value or ""))
    return " ".join("".join(c for c in text if not unicodedata.combining(c)).casefold().split())


def guess_language(text):
    """The UI language a name is most likely written in."""
    if any("ༀ" <= c <= "࿿" for c in text):
        return "bo"
    if any("一" <= c <= "鿿" or "㐀" <= c <= "䶿" for c in text):
        return "zh-Hans"
    return "en"


def clean_names(raw):
    """``{language: name}`` with every name trimmed; empty names dropped."""
    if not isinstance(raw, dict):
        raise HTTPException(422, "Names must map a language code to a name.")
    names = {}
    for language, name in raw.items():
        if language not in LANGUAGES:
            raise HTTPException(422, f"Names can be given in {', '.join(LANGUAGES)} only.")
        if name is None:
            continue
        if not isinstance(name, str):
            raise HTTPException(422, "Each name must be text.")
        name = " ".join(name.split())
        if len(name) > MAX_NAME:
            raise HTTPException(422, f"A name can be at most {MAX_NAME} characters.")
        if name:
            names[language] = name
    return names


def _built_in_tasks():
    from service.platform_catalogue import TASKS
    return {item["id"]: {"en": item["label"]} for item in TASKS}


def index(db):
    """``{(kind, key): names}`` for every named term, defaults included.
    Cached for the request's session."""
    cached = db.info.get("platform_terms")
    if cached is not None:
        return cached
    result = {("tag", key): {"en": key, **names} for key, names in DEFAULT_TAG_NAMES.items()}
    for row in db.query(Term).all():
        result[(row.kind, row.key)] = {**result.get((row.kind, row.key), {}), **(row.names or {})}
    db.info["platform_terms"] = result
    return result


def _forget(db):
    db.info.pop("platform_terms", None)


def names(db, kind, key):
    """The names of one term, or ``{}`` for one that has none (built-in tasks)."""
    return dict(index(db).get((kind, key), {}))


def editable(db, user, kind, key):
    """Whether ``user`` may change this term's names: its creator, or an admin."""
    if user is None or kind == "task" and key in _built_in_tasks():
        return False
    if user.role == ADMIN_ROLE:
        return True
    row = db.get(Term, (kind, key))
    return row is not None and row.created_by == user.id


def _same(wanted, key, candidate, aliases=()):
    """Whether any of ``wanted``'s names is the term's key or one of its names."""
    known = {fold(key), *(fold(name) for name in candidate.values()), *(fold(name) for name in aliases)}
    return any(fold(name) in known for name in wanted.values())


def _used(db, kind):
    if kind == "task":
        return {task for (task,) in db.query(Evaluation.task).distinct()}
    return {tag for (tags,) in db.query(Evaluation.tags) for tag in (tags or [])}


def _new_key(db, kind, names, source_language):
    if kind == "tag":
        return names.get(source_language) or next(iter(names.values()))
    base = re.sub(r"[^a-z0-9]+", "_", fold(names.get("en", ""))).strip("_")[:60] or f"task_{uuid.uuid4().hex[:8]}"
    taken = set(_built_in_tasks()) | _used(db, "task") | {key for (key,) in db.query(Term.key).filter(Term.kind == "task")}
    key, number = base, 2
    while key in taken:
        key, number = f"{base}_{number}", number + 1
    return key


def create(db, user, kind, raw_names, source_language, visible_keys, now):
    """Add a task or tag with its names, or return the existing one any of
    these names already belongs to. ``visible_keys`` are the keys of this kind
    the user can see on evaluations; others' private terms are not matched."""
    if kind not in KINDS:
        raise HTTPException(422, "Choose task or tag.")
    given = clean_names(raw_names)
    if not given:
        raise HTTPException(422, "Give the name in at least one language.")
    if source_language not in given:
        source_language = next(iter(given))
    known = index(db)
    candidates = dict(_built_in_tasks()) if kind == "task" else {key: known[("tag", key)] for key in DEFAULT_TAG_NAMES}
    for key in visible_keys:
        candidates.setdefault(key, known.get((kind, key), {}))
    for row in db.query(Term).filter(Term.kind == kind, Term.created_by == user.id):
        candidates[row.key] = known.get((kind, row.key), {})
    # Accept previous public task names without creating duplicates. Return only
    # canonical names, so the current UI remains consistent.
    legacy_task_names = {"question_answer": ("Questions & answers", "Question answering", "Q&A"),
                         "translation": ("Translation",)}
    for key, candidate in candidates.items():
        aliases = legacy_task_names.get(key, ()) if kind == "task" else ()
        if _same(given, key, candidate, aliases):
            return dict(kind=kind, key=key, names=candidate, existing=True, can_edit=editable(db, user, kind, key))
    key = _new_key(db, kind, given, source_language)
    row = db.get(Term, (kind, key))
    if row is not None:
        # The same tag text on evaluations this user cannot see: it is one tag.
        return dict(kind=kind, key=key, names=names(db, kind, key), existing=True, can_edit=editable(db, user, kind, key))
    db.add(Term(kind=kind, key=key, names=given, source_language=source_language,
                created_by=user.id, created_at=now, updated_at=now))
    db.commit()
    _forget(db)
    return dict(kind=kind, key=key, names=given, existing=False, can_edit=True)


def update(db, user, kind, key, raw_names, now):
    """Replace a term's names. Its creator or an admin only; an admin can
    also name a tag or task that predates this table."""
    if kind not in KINDS:
        raise HTTPException(404, "No such term.")
    if kind == "task" and key in _built_in_tasks():
        raise HTTPException(409, "Built-in task names are part of the app's translations.")
    row = db.get(Term, (kind, key))
    if row is None and not (kind == "tag" and key in DEFAULT_TAG_NAMES or key in _used(db, kind)):
        raise HTTPException(404, "No such term.")
    if not editable(db, user, kind, key):
        raise HTTPException(403, "Only the person who added this name, or an admin, can change it.")
    given = clean_names(raw_names)
    if not given:
        raise HTTPException(422, "Keep the name in at least one language.")
    if row is None:
        row = Term(kind=kind, key=key, source_language=guess_language(key), created_by=None, created_at=now)
        db.add(row)
    row.names, row.updated_at = given, now
    db.commit()
    _forget(db)
    return dict(kind=kind, key=key, names=names(db, kind, key), existing=True, can_edit=True)


def ensure(db, user, kind, key, now):
    """Give a task or tag saved on an evaluation a row if it has none, named
    by its key in the language it seems to be in, so its creator can add the
    other names later. Does not commit."""
    if kind == "task" and key in _built_in_tasks() or kind == "tag" and key in DEFAULT_TAG_NAMES:
        return
    if db.get(Term, (kind, key)) is not None:
        return
    language = guess_language(key)
    name = key.replace("_", " ") if kind == "task" and language == "en" else key
    db.add(Term(kind=kind, key=key, names={language: name}, source_language=language,
                created_by=user.id, created_at=now, updated_at=now))
    db.flush()
    _forget(db)


def overview(db):
    """Every task (but the built-in ones) and tag, with the languages it has
    no name in yet, for admins. Missing names first, most used first."""
    counts = {}
    for task, tags in db.query(Evaluation.task, Evaluation.tags):
        counts[("task", task)] = counts.get(("task", task), 0) + 1
        for tag in set(tags or []):
            counts[("tag", tag)] = counts.get(("tag", tag), 0) + 1
    known = index(db)
    built_in = _built_in_tasks()
    keys = {term for term in [*counts, *known] if not (term[0] == "task" and term[1] in built_in)}
    items = []
    for kind, key in keys:
        given = known.get((kind, key), {})
        items.append(dict(kind=kind, key=key, names=given, uses=counts.get((kind, key), 0),
                          default=kind == "tag" and key in DEFAULT_TAG_NAMES,
                          missing=[language for language in LANGUAGES if language not in given]))
    items.sort(key=lambda item: (-len(item["missing"]), -item["uses"], item["kind"], fold(item["key"])))
    return {"languages": list(LANGUAGES), "items": items}
