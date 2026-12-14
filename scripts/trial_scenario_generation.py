"""Run isolated, non-adopting scenario generation trials for review."""

import argparse
from contextlib import nullcontext
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import sys
from time import monotonic
from uuid import uuid4

_ROOT = Path(__file__).resolve().parents[1]
if __name__ == "__main__" and str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from game.generated_scenario_validation import GeneratedScenarioValidationError, validate_generated_scenario
from game.scenario_generation import ScenarioGenerationError, ScenarioGenerationRequest, generate_scenario
from game.scenario_generation_prompt import build_generation_prompt

_OUTPUT_ROOT = _ROOT / "artifacts" / "scenario_generation_trials"
_REAL_TRIALS = {
    1: ("CASE-101", {}),
    2: ("CASE-102", {}),
    3: ("CASE-103", {"actor": "エレナ"}),
    4: ("CASE-104", {"actor": "執事"}),
    5: ("CASE-105", {"missing_item": "古い写真", "motive": "形見の保護"}),
}
_FAKE_TRIALS = {
    1: ("CASE-002", {"actor": "主人"}),
    2: ("CASE-003", {"actor": "執事"}),
}
_GENERATED_ERRORS = {
    "case_id_mismatch", "invalid_generated_source", "invalid_generated_world",
    "invalid_generated_characters", "invalid_initial_clues", "generation_condition_mismatch",
}
_ENVELOPE_ERRORS = {"invalid_generation_request", "invalid_generation_candidate", "request_mismatch"}


class _Arguments(argparse.ArgumentParser):
    def error(self, message):
        # argparse's normal diagnostics can echo arbitrary command-line values.
        self.exit(2, "invalid_arguments; use --help\n")


def _arguments(argv):
    parser = _Arguments(description=__doc__, allow_abbrev=False)
    modes = parser.add_mutually_exclusive_group()
    for mode in ("dry-run", "fake", "real"):
        modes.add_argument(f"--{mode}", dest="mode", action="store_const", const=mode)
    parser.set_defaults(mode="dry-run")
    parser.add_argument("--trial", type=int, action="append", help="Trial number; repeat for distinct trials")
    parser.add_argument("--confirm-real", action="store_true", help="Explicitly confirm a live request")
    parser.add_argument("--save-unvalidated", action="store_true", help="Keep rejected candidate bytes separately")
    args = parser.parse_args(argv)
    trials = _FAKE_TRIALS if args.mode == "fake" else _REAL_TRIALS
    numbers = args.trial if args.trial is not None else ([] if args.mode == "real" else list(trials))
    if (not numbers or len(numbers) > len(_REAL_TRIALS) or len(set(numbers)) != len(numbers)
            or any(number not in trials for number in numbers)
            or (args.confirm_real and args.mode != "real")
            or (args.save_unvalidated and args.mode == "dry-run")):
        parser.error("trial selection")
    return args, [(number, trials[number]) for number in numbers]


def _real_provider():
    """Resolve credentials only after CLI approval gates have passed."""
    from bridge.config import load_config
    from bridge.framework_runtime import FrameworkRuntime
    from bridge.text_conversation import FrameworkTextProvider

    runtime = FrameworkRuntime()
    config = load_config(app_root=runtime.app_root, fw_root=runtime.fw_root)
    runtime.validate_live_text_config(config)
    return config.provider, config.model, FrameworkTextProvider(config=config)


def _fake_provider(request):
    from bridge.provider_contract import LLMRole, ResultStatus
    from tests.fakes.fake_llm import FakeLLM
    from tests.fakes.scripted_response import ScriptedResponse

    fixture = _ROOT / "tests" / "fixtures" / "valid" / f"{request.case_id.lower().replace('-', '_')}.json"
    return FakeLLM({
        LLMRole.SCENARIO_GENERATOR: [ScriptedResponse(ResultStatus.SUCCESS, fixture.read_bytes().decode("utf-8"))],
    })


def _output_root():
    if _OUTPUT_ROOT.resolve() != _OUTPUT_ROOT:
        raise ValueError("unsafe_output_root")
    return _OUTPUT_ROOT


def _plan(number, request):
    prompt = build_generation_prompt(request.case_id, request.conditions, request.error_categories)
    return {
        "trial": number, "case_id": request.case_id, "request_id": request.request_id,
        "conditions": dict(request.conditions), "prompt_characters": len(prompt),
        "prompt_utf8_bytes": len(prompt.encode("utf-8")),
    }


def _validation_status(record, error):
    record["error_code"] = error.code
    record["validation_category"] = error.category.value
    if error.code == "validation_unavailable":
        record.update(common_validation="UNAVAILABLE", generated_validation="NOT_RUN")
    elif error.code in _GENERATED_ERRORS:
        record.update(common_validation="PASS", generated_validation="FAIL")
    elif error.code not in _ENVELOPE_ERRORS:
        record["common_validation"] = "FAIL"


def _trial(number, request, mode, provider_name, model_name, provider, run_dir, save_unvalidated):
    record = _plan(number, request)
    started = monotonic()
    record.update(
        mode=mode, provider=provider_name, model=model_name,
        started_at=datetime.now(timezone.utc).isoformat(), generation_requests=0,
        response_utf8_bytes=None, candidate="FAIL", common_validation="NOT_RUN",
        generated_validation="NOT_RUN", error_code=None, validation_category=None,
        input_tokens=None, output_tokens=None, total_tokens=None, candidate_file=None,
    )
    raw_json = None
    prefix = f"trial_{number:02d}"

    def open_provider():
        return nullcontext(_fake_provider(request) if mode == "fake" else provider)

    try:
        record["generation_requests"] = 1
        candidate = generate_scenario(request, open_provider)
        record.update(candidate="PASS", response_utf8_bytes=len(candidate.raw_json))
        validated = validate_generated_scenario(request, candidate)
        record.update(common_validation="PASS", generated_validation="PASS")
        raw_json = validated.raw_json
        record["candidate_file"] = f"{prefix}_candidate.json"
    except ScenarioGenerationError as error:
        record["error_code"] = error.code
    except GeneratedScenarioValidationError as error:
        _validation_status(record, error)
        if save_unvalidated:
            raw_json = candidate.raw_json
            record["candidate_file"] = f"{prefix}_unvalidated.json"
    record["ended_at"] = datetime.now(timezone.utc).isoformat()
    record["elapsed_seconds"] = monotonic() - started
    if raw_json is not None:
        with (run_dir / record["candidate_file"]).open("xb") as stream:
            stream.write(raw_json)
    _write_result(run_dir / f"{prefix}_result.json", record)
    return record


def _write_result(path, record):
    with path.open("x", encoding="utf-8", newline="\n") as stream:
        json.dump(record, stream, ensure_ascii=False, indent=2)
        stream.write("\n")


def main(argv=None):
    args, trials = _arguments(argv)
    if args.mode == "real" and (not args.confirm_real or os.environ.get("VOICEMYSTERY_ALLOW_REAL_API") != "1"):
        print("real_trial_not_authorized", file=sys.stderr)
        return 2

    try:
        output = _output_root()
        run_id = f"{args.mode}-{uuid4().hex}"
        requests = [(number, ScenarioGenerationRequest(f"{run_id}-{number:02d}", case_id, conditions))
                    for number, (case_id, conditions) in trials]
        if args.mode == "dry-run":
            print(json.dumps({
                "mode": args.mode, "planned_requests": len(requests), "generation_requests": 0,
                "output_root": str(output), "trials": [_plan(number, request) for number, request in requests],
            }))
            return 0

        if args.mode == "real":
            if not sys.flags.isolated or not sys.dont_write_bytecode:
                print("real_trial_requires_python_I_B", file=sys.stderr)
                return 2
            try:
                provider_name, model_name, provider = _real_provider()
            except Exception:
                print("real_trial_configuration_invalid", file=sys.stderr)
                return 2
        else:
            provider_name, model_name, provider = "fake", "scripted-fixture", None

        run_dir = output / run_id
        run_dir.mkdir(parents=True, exist_ok=False)
        results = [
            _trial(number, request, args.mode, provider_name, model_name, provider, run_dir, args.save_unvalidated)
            for number, request in requests
        ]
        passed = sum(result["generated_validation"] == "PASS" for result in results)
        summary = {
            "mode": args.mode, "run_id": run_id, "trials": len(results), "passed": passed,
            # Unavailable validations are counted within failed, never within passed.
            "failed": len(results) - passed,
            "validation_unavailable": sum(result["common_validation"] == "UNAVAILABLE" for result in results),
            "app_generation_requests": len(results),
            "external_http_requests": 0 if args.mode == "fake" else None,
        }
        _write_result(run_dir / "summary.json", summary)
        print(json.dumps(summary | {"output_dir": str(run_dir)}))
        return 0 if passed == len(results) else 1
    except Exception:
        print("trial_execution_failed", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
