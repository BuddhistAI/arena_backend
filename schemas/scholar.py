"""A person's scholarly background, as they read and save it on their profile."""
from typing import List, Literal, Optional

from pydantic import BaseModel, ConfigDict, Field, field_validator

Background = Literal["monastic", "lay", "academic", "translator", "student", "other"]
Institution = Literal["monastic_college", "nunnery", "shedra", "university", "institute", "other"]
Tradition = Literal["geluk", "nyingma", "kagyu", "sakya", "jonang", "bon", "theravada",
                    "chan_zen", "pure_land", "rime", "other"]
Language = Literal["classical_tibetan", "modern_tibetan", "sanskrit", "pali", "classical_chinese",
                   "modern_chinese", "english", "japanese", "korean", "hindi", "nepali"]
Level = Literal["read", "translate", "native"]


def _text(value):
    """Trimmed, inner spaces collapsed; empty means not given."""
    if value is None:
        return None
    value = " ".join(str(value).split())
    return value or None


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Education(Strict):
    institution_type: Optional[Institution] = None
    name: str = Field(min_length=1, max_length=120)
    tradition: Optional[Tradition] = None
    degree: Optional[str] = Field(None, max_length=80)

    @field_validator("name", "degree", mode="before")
    @classmethod
    def trim(cls, value):
        return _text(value)


class LanguageLevel(Strict):
    language: Language
    level: Level


class ScholarBackground(Strict):
    background: Optional[Background] = None
    title: Optional[str] = Field(None, max_length=40)
    education: List[Education] = Field(default_factory=list, max_length=10)
    languages: List[LanguageLevel] = Field(default_factory=list, max_length=11)
    expertise: List[str] = Field(default_factory=list, max_length=20)
    public: bool = False

    @field_validator("title", mode="before")
    @classmethod
    def trim(cls, value):
        return _text(value)

    @field_validator("languages")
    @classmethod
    def one_level_each(cls, value):
        if len({item.language for item in value}) != len(value):
            raise ValueError("Give each language once.")
        return value

    @field_validator("expertise")
    @classmethod
    def topics(cls, value):
        topics = []
        for topic in value:
            topic = _text(topic)
            if topic is None:
                continue
            if len(topic) > 80:
                raise ValueError("A topic can be at most 80 characters.")
            if topic not in topics:
                topics.append(topic)
        return topics
