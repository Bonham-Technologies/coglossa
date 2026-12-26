from dataclasses import dataclass

from coglossa.config import CoglossaConfig
from coglossa.llm.agent import AgentRunner


class StageError(Exception):
    """A required stage failed; the run cannot continue. Message is user-facing."""


@dataclass(frozen=True)
class StageContext:
    cfg: CoglossaConfig
    runner: AgentRunner
    target_lang: str
    # CGL-284: what the people who asked for the translation wrote for the translators, word for
    # word; "": nothing. Only the requests that choose wording get it (takes_instructions).
    instructions: str = ""
