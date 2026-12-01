"""Deterministic eval for OKR KR auto-link threshold and preconditions."""
from __future__ import annotations

import json
from typing import Any, Dict, List, Optional, Tuple

from bigas.eval.base import (
    BaseUseCaseEvaluator,
    EvalFixture,
    EvalUsage,
    register_use_case,
    register_use_case_alias,
    reject_customer_identifiers,
)
from bigas.eval.pack import EvalPack, load_pack
from bigas.okr.auto_link import evaluate_fixture_case

PACK_ID = "okr-kr-auto-link"


def _parse_payload(fixture: EvalFixture, pack: EvalPack) -> Dict[str, Any]:
    reject_customer_identifiers(fixture.to_dict())
    raw = (fixture.input_text or "").strip()
    if not raw:
        raw = str((pack.fixture or {}).get("input") or "").strip()
    if not raw:
        raise ValueError("okr-kr-auto-link fixture is missing input JSON")
    data = json.loads(raw)
    if not isinstance(data, dict):
        raise ValueError("okr-kr-auto-link fixture input must be a JSON object")
    return data


class OkrKrAutoLinkEvaluator(BaseUseCaseEvaluator):
    use_case_id = "okr-kr-auto-link"
    display_name = "OKR card-to-KR auto-link"
    pack_id = PACK_ID
    _pack: Optional[EvalPack] = None

    @property
    def pack(self) -> EvalPack:
        if self._pack is None:
            self._pack = load_pack(self.pack_id)
        return self._pack

    def default_fixture(self) -> EvalFixture:
        fixtures = self.default_fixtures()
        if fixtures:
            return fixtures[0]
        return EvalFixture("Bigas", "https://github.com/mckort/bigas")

    def default_fixtures(self) -> List[EvalFixture]:
        raws = list(self.pack.fixtures or [])
        if not raws and self.pack.fixture:
            raws = [self.pack.fixture]
        return [EvalFixture.from_dict(dict(item)) for item in raws] or [
            EvalFixture("Bigas", "https://github.com/mckort/bigas")
        ]

    def get_judge_rubric(self) -> str:
        extra = self.pack.rubric or ""
        return (
            "Score conservative KR auto-linking on frozen fixture cases "
            "(threshold and manual-override preconditions only).\n"
            f"{extra}"
        )

    def run(self, fixture: EvalFixture, model_id: str) -> Tuple[Dict[str, Any], EvalUsage]:
        del model_id
        payload = _parse_payload(fixture, self.pack)
        cases = list(payload.get("cases") or [])
        results = [evaluate_fixture_case(dict(c)) for c in cases]
        passed = sum(1 for r in results if r.get("pass"))
        output = {
            "pack_id": self.pack.id,
            "cases": results,
            "pass_count": passed,
            "case_count": len(results),
            "all_passed": passed == len(results) and len(results) > 0,
        }
        return output, EvalUsage()


register_use_case(OkrKrAutoLinkEvaluator)
register_use_case_alias("okr-kr-auto-link", OkrKrAutoLinkEvaluator)