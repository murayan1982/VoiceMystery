"""R13: a deterministic incident plan, separate from the active generation pipeline."""

from dataclasses import dataclass, field
import json

from game.generated_scenario_validation import validate_generated_reachability
from game.scenario_generation import (
    ScenarioGenerationError, ScenarioGenerationRequest, UnvalidatedScenarioCandidate,
)
from game.scenario_reachability import ReachabilityRoute
from game.scenario_schema import DEDUCTION_FIELDS


@dataclass(frozen=True, slots=True)
class Timeline:
    """Minutes since midnight on the same day."""

    last_seen: int = 540
    window_start: int = 550
    removed: int = 555
    stored: int = 560
    window_end: int = 570
    discovered: int = 585
    interview: int = 600

    def validate(self) -> None:
        times = (self.last_seen, self.window_start, self.removed, self.stored,
                 self.window_end, self.discovered, self.interview)
        if (any(type(t) is not int or not 0 <= t < 1440 for t in times)
                or not self.last_seen < self.window_start <= self.removed < self.stored
                <= self.window_end < self.discovered < self.interview):
            raise ScenarioGenerationError("invalid_timeline")


@dataclass(frozen=True, slots=True)
class IncidentSkeleton:
    """The probe has factual anchors and placeholder strings. It cannot be adopted."""

    request: ScenarioGenerationRequest
    timeline: Timeline
    probe: bytes = field(repr=False)
    version: str = "study-transfer-v1"


def _choice(correct: str, alternative: str, *, first: bool) -> list[dict]:
    labels = (correct, alternative) if first else (alternative, correct)
    return [dict(id=key, label=label, aliases=[]) for key, label in zip(("option_a", "option_b"), labels)]


def _study_transfer(request: ScenarioGenerationRequest, timeline: Timeline) -> dict:
    conditions = request.conditions
    actor = conditions.get("actor", "管理人")
    other = "管理人" if actor == "エレナ" else actor
    actor_id = "elena" if actor == "エレナ" else "keeper"
    people = [
        dict(id="elena", name="エレナ", role="屋敷の案内役", interactive=True,
             portrait_asset_id="portrait_elena_normal", personality="未生成"),
        dict(id="keeper", name=other, role="資料の管理役", interactive=False, personality="未生成"),
    ]
    vocabulary = {"actor": [dict(id=p["id"], label=p["name"], aliases=[]) for p in people]}
    truth = {"actor_id": actor_id, "summary": "未生成"}
    for key, default, alternatives in (
        ("method", "書類箱に入れて運ぶ", ("布で包んで運ぶ", "手提げ袋で運ぶ")),
        ("motive", "湿気から守る", ("整理のため", "来客に見せるため")),
        ("location", "書斎の保管庫", ("書斎の机の引き出し", "書斎の本棚")),
    ):
        answer = conditions.get(key, default)
        first = key == "motive"
        vocabulary[key] = _choice(answer, next(label for label in alternatives if label != answer), first=first)
        truth[f"{key}_id"] = "option_a" if first else "option_b"

    # Each fact has one purpose. The denial contradicts the recorded removal.
    item = conditions.get("missing_item", "古い植物標本帳")
    method, motive, location = (next(c["label"] for c in vocabulary[key] if c["id"] == truth[f"{key}_id"])
                                for key in DEDUCTION_FIELDS[1:])
    # Each record names the next source, so the player can follow the paper trail.
    records = ("持出簿", "運搬票", "管理票", "保管票")
    entries = (
        (timeline.last_seen, f"書斎の点検簿に「{item}を確認」と記載。"),
        (timeline.removed, f"{records[0]}の「{item}」の受領欄に「{actor}」の署名。添付は{records[1]}。"),
        (timeline.removed, f"{records[1]}の運搬方法欄に「{method}」と記載。作業理由は{records[2]}に記載。"),
        (timeline.removed, f"{records[2]}の作業理由欄に「{motive}」と記載。移動先は{records[3]}に記載。"),
        (timeline.stored, f"{records[3]}の初回保管欄に「{location}」と記載。"),
        (timeline.discovered, f"書斎で{item}の紛失が発覚。点検簿の確認後の移動は{records[0]}に記録される。"),
    )
    facts = [dict(id=f"FT-{i:03}", canonical_text=f"{minute // 60:02}:{minute % 60:02} {event}")
             for i, (minute, event) in enumerate(entries, 1)]
    testimony = dict(id="TS-001", speaker_id=actor_id, truthfulness="false",
                     contradicts_fact_ids=["FT-002"], canonical_text="未生成")
    sources = ((0, 1), (2,), (3,), (4,))
    clues = [dict(id=f"CL-{i:03}", title="未生成", required=True,
                  canonical_evidence="\n".join(facts[n]["canonical_text"] for n in refs),
                  fact_ids=[facts[n]["id"] for n in refs], testimony_ids=["TS-001"] if i == 1 else [])
             for i, refs in enumerate(sources, 1)]
    required = tuple(clue["id"] for clue in clues if clue["required"])
    rules = {key: dict(points=25, evidence_clue_ids=[clue_id])
             for key, clue_id in zip(DEDUCTION_FIELDS, required, strict=True)}
    disclosures = [dict(id="rule_initial", target_clue_id=required[0], conditions={"type": "initial"})]
    intents = []
    for i, purpose in enumerate(("transport", "reason", "storage"), 1):
        intent = "ask_" + purpose
        intents.append(dict(id=intent, label=records[i], description="未生成"))
        disclosures.append(dict(id="rule_" + purpose, target_clue_id=required[i], conditions={"all": [
            {"type": "clue_discovered", "clue_id": required[i - 1]},
            {"type": "intent_matches", "intent_ids": [intent]},
        ]}))

    return {
        "schema_version": "1.0",
        "metadata": dict(id=request.case_id, title="未生成", source="generated", genre="mystery",
                         difficulty="standard", estimated_minutes=12),
        "world": dict(setting="屋敷", location="書斎", background_asset_id="bg_manor_study",
                      incident_type="loss", missing_item=item),
        "characters": people,
        "public_overview": facts[-1]["canonical_text"],
        "truth": truth,
        "facts": facts,
        "testimonies": [testimony],
        "clues": clues,
        "intents": intents,
        "deduction_vocabulary": vocabulary,
        "disclosure_rules": disclosures,
        "deduction_rules": rules,
        "endings": {k: dict(title="未生成", text="未生成") for k in ("complete", "partial", "unresolved")},
    }


def validate_skeleton(skeleton: IncidentSkeleton) -> ReachabilityRoute:
    """Check all existing local rules and bind the facts to this version's plan."""
    if type(skeleton) is not IncidentSkeleton or skeleton.version != "study-transfer-v1":
        raise ScenarioGenerationError("invalid_skeleton")
    if type(skeleton.timeline) is not Timeline or type(skeleton.request) is not ScenarioGenerationRequest:
        raise ScenarioGenerationError("invalid_skeleton")
    skeleton.timeline.validate()
    request = skeleton.request
    probe = UnvalidatedScenarioCandidate(request.request_id, request.case_id, skeleton.probe)
    result = validate_generated_reachability(request, probe)
    if len(result.route.steps) > 4 or any(len(step.intent_ids) != 1 for step in result.route.steps):
        raise ScenarioGenerationError("invalid_skeleton_route")
    if result.scenario_data() != _study_transfer(request, skeleton.timeline):
        raise ScenarioGenerationError("skeleton_mismatch")
    return result.route


def build_skeleton(request: ScenarioGenerationRequest, *, timeline: Timeline = Timeline()) -> IncidentSkeleton:
    if type(request) is not ScenarioGenerationRequest or type(timeline) is not Timeline:
        raise ScenarioGenerationError("invalid_skeleton")
    timeline.validate()
    probe = json.dumps(_study_transfer(request, timeline), ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    skeleton = IncidentSkeleton(request, timeline, probe)
    validate_skeleton(skeleton)
    return skeleton
