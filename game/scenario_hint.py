"""Offer a single investigation direction without exposing private scenario data."""

from collections.abc import Mapping
from typing import Any, Literal, TypedDict

from game.clue_state import ClueState
from game.disclosure_rules import select_disclosure_candidates


class ScenarioHint(TypedDict):
    kind: Literal["specific", "general"]
    text: str


# Only application-owned terms can enter the template. Never copy an intent
# label, description or an arbitrary substring of scenario text into the reply.
_TOPICS = ("鍵", "監査指示", "当番表", "装備点検映像", "修理票", "書斎", "図書室", "保管場所")
_GENERAL = "これまでに取得した証拠や事件概要を見直し、まだ確認していない点について尋ねてみましょう。"


def build_hint(scenario: Mapping[str, Any], state: ClueState) -> ScenarioHint:
    """Match a public topic to a productive single intent in declaration order."""
    public = [scenario["public_overview"]]
    for clue in scenario["clues"]:
        if clue["id"] in state.discovered_clue_ids:
            public.extend((clue["title"], clue["canonical_evidence"]))

    for intent in scenario["intents"]:
        if not select_disclosure_candidates(scenario, state, (intent["id"],)):
            continue
        for field in ("label", "description"):
            for topic in _TOPICS:
                if topic in intent[field] and any(topic in text for text in public):
                    return {"kind": "specific", "text": f"「{topic}」について、もう少し詳しく尋ねてみましょう。"}
    return {"kind": "general", "text": _GENERAL}
