"""Local browser fixture with live employer openings and the regular résumé importer."""
import base64
import json
import os
import sys
from contextlib import redirect_stdout

from rolewatch import onboarding, resume
from rolewatch.criteria import SearchCriteria


def main():
    request = json.load(sys.stdin)
    if request["action"] == "search":
        criteria = SearchCriteria.model_validate(request["criteria"]).model_dump()
        skills = request.get("skills", [])
        with redirect_stdout(sys.stderr):
            jobs = onboarding.search_openings(criteria, onboarding.public_openings(), profile_skills=skills)
        print(json.dumps({"postings": jobs[:3], "opening": onboarding.card(jobs[0], criteria, profile_skills=skills) if jobs else None}))
        return

    with redirect_stdout(sys.stderr):
        result = read_resume(request)
    print(json.dumps(result))


def read_resume(request):
    content = base64.b64decode(request["content"])
    try:
        text = resume.extract_text(content, request["type"])
        if not os.getenv("OPENAI_API_KEY"):
            return {"status": 503, "detail": "Résumé autofill needs an OpenAI key in this local preview."}
        draft = resume.preview({"facts": [], "languages": []}, text, request["filename"], anonymous=True)
    except ValueError as exc:
        return {"status": 422, "detail": str(exc)}
    except RuntimeError:
        return {"status": 503, "detail": "Résumé autofill couldn’t reach the AI service. Try again in a moment."}
    if not any(draft[key] for key in ("skills", "languages", "work_history", "education", "certifications")):
        return {"status": 422, "detail": "We couldn’t pick out enough experience from this file. Try another résumé."}
    return draft


if __name__ == "__main__":
    main()
