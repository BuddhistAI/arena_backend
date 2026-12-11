"""Challenge Dataset: the one zip a participant downloads to take part,
whatever the task (OCR, MCQ, translation…). It holds everything public about
the Challenge's data and nothing private:

    inputs.jsonl              the Inputs, exactly as uploaded
    sample_submission.jsonl   the Predictions File format, one row per Input id
    README.md                 how to run inference and submit
    images/p1.png …           the Media Archive's files, when the Challenge has one

Media files sit at their paths in the Media Archive, so each Input's ``media``
path is relative to the unzipped folder. The Ground Truth is never read here.

    key = store_dataset(storage, challenge.id, inputs=inputs, scorer=scorer, media_archive=archive)

The README depends only on the data and the Scorer, so the Dataset is rebuilt
when those change, never for a title or description edit.
"""

from __future__ import annotations

import json
import shutil
import tempfile
import uuid
import zipfile
from typing import BinaryIO, Iterable, Optional, Protocol

from models.challenge import Direction
from ports.object_storage import ObjectStorage, public_key
from service import scorer_catalogue

INPUTS_NAME = "inputs.jsonl"
SAMPLE_SUBMISSION_NAME = "sample_submission.jsonl"
README_NAME = "README.md"

# Top-level names the Dataset writes itself; a Media Archive file may not use
# them. Compared case-insensitively, as macOS and Windows unzip them.
RESERVED_NAMES = frozenset(name.casefold() for name in (INPUTS_NAME, SAMPLE_SUBMISSION_NAME, README_NAME))

_COPY_CHUNK_BYTES = 1024 * 1024

_DIRECTION_PHRASES = {
    Direction.LOWER_IS_BETTER: "lower is better",
    Direction.HIGHER_IS_BETTER: "higher is better",
}


class DatasetScorer(Protocol):
    """The Scorer facts the Dataset needs, as ``ValidScorer`` and ``Challenge`` hold them."""

    @property
    def name(self) -> str: ...

    @property
    def label(self) -> str: ...

    @property
    def direction(self) -> Direction | str: ...

    @property
    def params(self) -> dict: ...

    @property
    def package_version(self) -> str: ...


def store_dataset(
    storage: ObjectStorage,
    challenge_id: uuid.UUID,
    *,
    inputs: bytes,
    scorer: DatasetScorer,
    media_archive: Optional[BinaryIO] = None,
) -> str:
    """Build the Dataset and store it publicly under a new key, so a rebuild
    never overwrites an object the database still points at.

    Returns:
        The key: ``challenges/<id>/<upload id>/dataset.zip`` under the public prefix.
    """
    key = public_key("challenges", str(challenge_id), uuid.uuid4().hex, "dataset.zip")
    # On disk, not in memory: with media the Dataset is as large as the archive.
    with tempfile.TemporaryFile() as dataset:
        build_dataset(dataset, inputs=inputs, scorer=scorer, media_archive=media_archive)
        dataset.seek(0)
        storage.put(key, dataset, content_type="application/zip")
    return key


def build_dataset(
    out: BinaryIO, *, inputs: bytes, scorer: DatasetScorer, media_archive: Optional[BinaryIO] = None
) -> None:
    """Write the Dataset zip to ``out``.

    Args:
        out: A writable, seekable binary file; a temporary file for large media.
        inputs: The Inputs JSONL, already validated.
        scorer: The Scorer the Challenge is scored with.
        media_archive: The Media Archive (a seekable zip), or None. It is read
            entry by entry, never whole, and left at position 0.
    """
    input_ids = list(scorer_catalogue.load_inputs(inputs).keys())
    with zipfile.ZipFile(out, "w", compression=zipfile.ZIP_DEFLATED, allowZip64=True) as dataset:
        dataset.writestr(INPUTS_NAME, inputs)
        dataset.writestr(SAMPLE_SUBMISSION_NAME, sample_predictions_file(scorer.name, input_ids))
        dataset.writestr(README_NAME, readme(scorer, input_count=len(input_ids), has_media=media_archive is not None))
        if media_archive is not None:
            _copy_media(media_archive, dataset)


def sample_predictions_file(scorer_name: str, input_ids: Iterable[str]) -> bytes:
    """The sample Predictions File: one ``{"id", "prediction"}`` row per Input
    id, in the given order, with the Scorer's placeholder Prediction.

    Raises:
        scorer_catalogue.UnknownScorerError: If no Scorer has that name.
    """
    placeholder = scorer_catalogue.describe_scorer(scorer_name)["sample_prediction"]
    return "".join(
        json.dumps({"id": input_id, "prediction": placeholder}, ensure_ascii=False) + "\n"
        for input_id in input_ids
    ).encode("utf-8")


def readme(scorer: DatasetScorer, *, input_count: int, has_media: bool) -> str:
    """The Dataset's README.md."""
    direction = _DIRECTION_PHRASES[Direction(scorer.direction)]
    params = json.dumps(scorer.params, ensure_ascii=False, sort_keys=True)
    files = [
        f"{INPUTS_NAME:<26}the {input_count} Input{'' if input_count == 1 else 's'}: "
        "one {\"id\", \"input\"} object per line",
        f"{SAMPLE_SUBMISSION_NAME:<26}the format to submit: one {{\"id\", \"prediction\"}} per Input id",
        f"{README_NAME:<26}this file",
    ]
    run_step = f"1. Run your model, prompt or skill on every Input in `{INPUTS_NAME}`."
    if has_media:
        files.append(f"{'(other files)':<26}the media: each Input's `media` is a path inside this folder")
        run_step += " An Input's `media` field is the path of its image or audio file, relative to this folder."
    return "\n".join([
        "# Challenge dataset",
        "",
        "Everything you need to take part in this Challenge. The Ground Truth is",
        "not included: it stays private and is used only to score Submissions.",
        "",
        "## Files",
        "",
        "```",
        *files,
        "```",
        "",
        "## How to take part",
        "",
        run_step,
        f"2. Write one `{{\"id\", \"prediction\"}}` object per line, for exactly the Input ids",
        f"   (no more, no fewer), in the format of `{SAMPLE_SUBMISSION_NAME}`.",
        "3. Submit that Predictions File on the BuddhistAI arena as a Model, Prompt or Skill.",
        "",
        "## Scoring",
        "",
        f"- Scorer: {scorer.label} (`{scorer.name}`), {direction}",
        f"- Parameters: `{params}`",
        f"- Scored with buddhist-eval {scorer.package_version}",
        "  ([run it yourself](https://github.com/BuddhistAI/buddhist-eval))",
        "",
    ])


def _copy_media(media_archive: BinaryIO, dataset: zipfile.ZipFile) -> None:
    """Copy every file of the Media Archive into the Dataset at the same path,
    streaming each one so a 2 GB archive is never held in memory."""
    media_archive.seek(0)
    try:
        with zipfile.ZipFile(media_archive) as media:
            for info in media.infolist():
                if info.is_dir():
                    continue
                copy = zipfile.ZipInfo(info.filename, date_time=info.date_time)
                # Images and audio are compressed already; keep what the admin chose.
                copy.compress_type = info.compress_type if info.compress_type == zipfile.ZIP_STORED else zipfile.ZIP_DEFLATED
                copy.file_size = info.file_size
                with media.open(info) as source, dataset.open(copy, "w") as target:
                    shutil.copyfileobj(source, target, _COPY_CHUNK_BYTES)
    finally:
        media_archive.seek(0)
