"""Evaluate the standalone Jev screening comparison on the fixture panel."""
import os

from ...jev import assess_posting
from . import screening
from .screening import score as score
from .screening import summary as summary


def cases(args):
    return screening.screening_cases(args, engine="jev")


def run(case):
    envelope = screening._restore_archived_pay(case["input"], saved_profile=True)
    return {"result": assess_posting(envelope["posting"], envelope["profile"],
                                    os.getenv("AI_GATEWAY_API_KEY", "").strip())}
